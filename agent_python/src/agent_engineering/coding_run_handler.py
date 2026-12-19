"""Resume the Coding Agent through leased task state and operation journals."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from agent_engineering.coding_agent import CodingAgentError, CodingAgentOrchestrator
from agent_engineering.coding_budget import coding_budget_context
from agent_engineering.coding_run_dispatcher import DurableCodingRunDispatcher
from agent_engineering.coding_run_patch_executor import (
    apply_patch_durably,
    reconcile_interrupted_patch_in_workspace,
)
from agent_engineering.coding_run_reconciliation import (
    PatchRecoveryAction,
    ValidationRecoveryAction,
)
from agent_engineering.coding_run_store import SQLiteCodingRunStore
from agent_engineering.coding_run_validation_executor import (
    reconcile_interrupted_validation,
    run_validation_durably,
)
from agent_engineering.coding_run_worker import AsyncCodingRunWorker, CodingRunExecutionContext
from agent_engineering.durable_coding import (
    CodingOperationKind,
    CodingOperationRecord,
    CodingOperationStatus,
    CodingRunRecord,
    CodingRunStatus,
    DurableCodingError,
)
from agent_engineering.patch_application import (
    FilePatch,
    ScopedPatchApplier,
    StaleFileContent,
    _render_patch_diff,
)
from agent_engineering.queue import SQLiteRunQueue
from agent_engineering.runtime_control import RunCancelledError
from agent_engineering.task_execution import (
    TaskExecutionContext,
    TaskExecutionDeferred,
    TaskExecutionEngine,
)
from agent_engineering.task_execution_store import SQLiteTaskExecutionStore
from agent_engineering.task_planning import Task, TaskPlan, TaskStatus
from agent_engineering.validation import ValidationError
from agent_engineering.worker import SQLiteWorkerLeaseStore

_WORKFLOW_OPERATION_PREFIX = "coding-workflow:"
_REVIEW_DIFF_LIMIT_BYTES = 32 * 1024
_REVIEW_NOTE_LIMIT = 500


def _key(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()


def _operation_prefix(run_id: str, kind: CodingOperationKind, *parts: str) -> str:
    return f"{_WORKFLOW_OPERATION_PREFIX}{kind.value}:{_key(run_id, *parts)}:"


def _payload(operation: CodingOperationRecord) -> dict[str, Any]:
    return json.loads(operation.result_json or "{}")


def _attempts(
    operations: tuple[CodingOperationRecord, ...], prefix: str
) -> list[CodingOperationRecord]:
    return [operation for operation in operations if operation.operation_id.startswith(prefix)]


async def _start(
    context: CodingRunExecutionContext,
    kind: CodingOperationKind,
    prefix: str,
    fingerprint: str,
    *,
    task_id: str | None = None,
) -> CodingOperationRecord:
    operations = await context.list_operations()
    attempts = _attempts(operations, prefix)
    if attempts and attempts[-1].status is CodingOperationStatus.INTENT:
        intent = attempts[-1]
        if intent.input_fingerprint != fingerprint:
            raise DurableCodingError("persisted operation belongs to different inputs")
    else:
        now = datetime.now(UTC)
        intent = await context.create_operation(CodingOperationRecord(
            operation_id=f"{prefix}{len(attempts)}",
            run_id=context.run_id,
            task_id=task_id,
            kind=kind,
            sequence=max((op.sequence for op in operations), default=-1) + 1,
            status=CodingOperationStatus.INTENT,
            input_fingerprint=fingerprint,
            result_json=None,
            version=0,
            created_at=now,
            updated_at=now,
        ))
    return await context.save_operation(
        intent.transition(CodingOperationStatus.STARTED), expected_version=intent.version
    )


async def _retire(
    context: CodingRunExecutionContext,
    operation: CodingOperationRecord,
    reason: str,
) -> None:
    await context.save_operation(
        operation.transition(
            CodingOperationStatus.FAILED, result={**_payload(operation), "reason": reason}
        ),
        expected_version=operation.version,
    )


class _TaskFailure(CodingAgentError):
    """Known failure before the task attempted a file mutation."""


@dataclass(frozen=True, slots=True)
class _TaskExecutor:
    loop: asyncio.AbstractEventLoop
    execute_async: Callable[[Task, TaskExecutionContext], Awaitable[str]]

    def execute(self, task: Task, context: TaskExecutionContext) -> str:
        future = asyncio.run_coroutine_threadsafe(self.execute_async(task, context), self.loop)
        try:
            return future.result()
        except _TaskFailure:
            raise
        except Exception as exc:
            # Persistence and side-effect interruptions must be reconciled before
            # the engine records a terminal task result.
            raise TaskExecutionDeferred(str(exc)) from exc


class DurableCodingRunHandler:
    """Execute explicitly admitted runs for one trusted repository workspace."""

    def __init__(
        self,
        orchestrator: CodingAgentOrchestrator,
        task_store: SQLiteTaskExecutionStore,
        *,
        repository_id: str,
        task_lease_seconds: float = 30,
        validation_quiesced: Callable[[CodingOperationRecord], bool] | None = None,
        execution_check: Callable[[CodingRunRecord], None] | None = None,
        max_repair_attempts: int = 1,
    ) -> None:
        if not repository_id.strip():
            raise ValueError("repository_id must be non-empty")
        if (
            not isinstance(max_repair_attempts, int)
            or isinstance(max_repair_attempts, bool)
            or not 0 <= max_repair_attempts <= 2
        ):
            raise ValueError("max_repair_attempts must be an integer from 0 to 2")
        self.orchestrator = orchestrator
        self.task_store = task_store
        self.repository_id = repository_id
        self.task_lease_seconds = task_lease_seconds
        self.validation_quiesced = validation_quiesced
        self.execution_check = execution_check
        self.max_repair_attempts = max_repair_attempts

    async def execute(self, context: CodingRunExecutionContext) -> dict[str, Any]:
        run = await context.load_run()
        if run is None or run.repository_id != self.repository_id:
            raise CodingAgentError("run does not belong to the configured repository")
        if run.proposal is None or run.approval is None:
            raise CodingAgentError("durable execution requires explicitly persisted approval")
        operations = await context.list_operations()
        report_prefix = _operation_prefix(run.run_id, CodingOperationKind.FINAL_REPORT)
        reports = _attempts(operations, report_prefix)
        if reports and reports[-1].status is CodingOperationStatus.SUCCEEDED:
            return await self._finish_run(context, run, _payload(reports[-1]))
        if run.status not in {
            CodingRunStatus.APPROVED, CodingRunStatus.EXECUTING, CodingRunStatus.VALIDATING,
        }:
            raise CodingAgentError(f"durable execution cannot continue from {run.status.value}")

        await asyncio.to_thread(context.ensure_execution_allowed)
        if run.phase.startswith("automatic_repair_") or run.phase in {
            "repair_validation", "repair_failed",
        }:
            # A previous repair may already have generated or applied patches.
            # Its durable phase prevents restarting the attempt counter.
            await context.save_run(
                run.transition(CodingRunStatus.NEEDS_REVIEW, phase="interrupted_repair"),
                expected_version=run.version,
            )
            raise CodingAgentError("interrupted repair requires human review")
        if self.execution_check is not None:
            try:
                await asyncio.to_thread(self.execution_check, run)
            except ValueError as exc:
                plan = run.proposal.plan
                report = await self._report(context, run, plan, "execution_policy", str(exc))
                return await self._persist_report(context, run, reports, report_prefix, report)

        for operation in operations:
            if (
                operation.kind in {
                    CodingOperationKind.PATCH_GENERATION,
                    CodingOperationKind.PATCH_APPLICATION,
                    CodingOperationKind.VALIDATION,
                }
                and not operation.operation_id.startswith(_WORKFLOW_OPERATION_PREFIX)
            ):
                if run.status in {CodingRunStatus.EXECUTING, CodingRunStatus.VALIDATING}:
                    await context.save_run(
                        run.transition(
                            CodingRunStatus.NEEDS_REVIEW, phase="unrecognized_operation_journal"
                        ),
                        expected_version=run.version,
                    )
                raise CodingAgentError(
                    "prior operations require reconciliation by the original host"
                )
            if operation.kind is CodingOperationKind.PATCH_GENERATION and operation.task_id:
                expected = self._generation_fingerprint(run, operation.task_id)
                if operation.input_fingerprint != expected:
                    raise CodingAgentError("run is bound to a different workspace or proposal")
        plan = await asyncio.to_thread(self._load_plan, run)
        if run.status is CodingRunStatus.VALIDATING and any(
            task.status is not TaskStatus.COMPLETED for task in plan.tasks
        ):
            raise DurableCodingError("validation requires a completed persisted task plan")
        if run.status is CodingRunStatus.APPROVED:
            run = await context.save_run(
                run.transition(CodingRunStatus.EXECUTING), expected_version=run.version
            )
        failure: str | None = None
        if run.status is CodingRunStatus.EXECUTING:
            applier = self.orchestrator.patch_applier.for_run()
            plan = await self._execute_tasks(context, run, plan, applier)
            failure = next(
                (task.error for task in plan.tasks if task.status is TaskStatus.FAILED), None
            )
            if failure is None:
                run = await context.save_run(
                    run.transition(CodingRunStatus.VALIDATING), expected_version=run.version
                )

        failure_stage = "task" if failure else None
        repair_attempts: list[dict[str, Any]] = []
        if failure is None:
            failure = await self._validate(context, run, validation_round=0)
            if failure:
                failure_stage = "validation"
        if failure and failure_stage == "validation":
            failure, run, repair_attempts = await self._repair_after_validation(
                context, run, plan, failure,
            )
            if failure is None:
                failure_stage = None
            elif repair_attempts:
                failure_stage = (
                    "repair" if repair_attempts[-1]["status"] in {"failed", "no_change"}
                    else "validation"
                )
        await asyncio.to_thread(context.ensure_execution_allowed)
        report = await self._report(context, run, plan, failure_stage, failure)
        report["repair_attempts"] = repair_attempts
        return await self._persist_report(context, run, reports, report_prefix, report)

    async def _persist_report(
        self,
        context: CodingRunExecutionContext,
        run: CodingRunRecord,
        reports: list[CodingOperationRecord],
        report_prefix: str,
        report: dict[str, Any],
    ) -> dict[str, Any]:
        assert run.proposal is not None
        if reports and reports[-1].status is CodingOperationStatus.STARTED:
            started = reports[-1]
        else:
            started = await _start(
                context, CodingOperationKind.FINAL_REPORT, report_prefix, run.proposal.fingerprint
            )
        try:
            finished = started.transition(CodingOperationStatus.SUCCEEDED, result=report)
            finished.to_json()
        except DurableCodingError:
            # Keep the existing result usable if its serialized envelope is
            # already close to the journal's size limit.
            report["review"] = {"version": 1, "omitted_reason": "report_size_limit"}
            finished = started.transition(CodingOperationStatus.SUCCEEDED, result=report)
        await context.save_operation(finished, expected_version=started.version)
        return await self._finish_run(context, run, report)

    def _load_plan(self, run: CodingRunRecord) -> TaskPlan:
        assert run.proposal is not None
        initial = replace(run.proposal.plan, plan_id=f"coding:{_key(run.run_id)}", version=0)
        plan = self.task_store.load(initial.plan_id)
        if plan is None:
            if run.status is CodingRunStatus.VALIDATING:
                raise DurableCodingError("validating run is missing its persisted task plan")
            return self.task_store.save(initial, expected_version=0)
        original = tuple(
            replace(task, status=TaskStatus.PENDING, result=None, error=None) for task in plan.tasks
        )
        if plan.goal != initial.goal or original != initial.tasks:
            raise DurableCodingError("persisted task graph differs from the approved proposal")
        return plan

    def _generation_fingerprint(self, run: CodingRunRecord, task_id: str) -> str:
        assert run.proposal is not None
        return _key(run.proposal.fingerprint, str(self.orchestrator.workspace.root), task_id)

    async def _execute_tasks(
        self,
        context: CodingRunExecutionContext,
        run: CodingRunRecord,
        plan: TaskPlan,
        applier: ScopedPatchApplier,
    ) -> TaskPlan:
        loop = asyncio.get_running_loop()
        owner = uuid4().hex

        async def execute(task: Task, lease: TaskExecutionContext) -> str:
            guarded = context.with_guard(lease.ensure_current)
            patches = await self._patch_candidates(guarded, run, task)
            for index, patch in enumerate(patches):
                await self._apply(guarded, run, task, index, patch, applier)
            guarded.ensure_current()
            return f"Completed {len(patches)} approved patch(es)."

        engine = TaskExecutionEngine(
            self.task_store, self.task_store, _TaskExecutor(loop, execute),
            lease_seconds=self.task_lease_seconds,
        )
        # Keep the synchronous task engine off the default executor. Its callback
        # waits on coroutines which use that executor for SQLite and provider IO.
        with ThreadPoolExecutor(max_workers=1) as thread:
            while not any(task.status is TaskStatus.FAILED for task in plan.tasks):
                if all(task.status is TaskStatus.COMPLETED for task in plan.tasks):
                    break
                await asyncio.to_thread(context.ensure_execution_allowed)
                claim = await asyncio.to_thread(
                    engine.claim_next, plan.plan_id, owner, recover_running_first=True
                )
                if claim is None:
                    raise TaskExecutionDeferred("waiting for the outstanding task lease")
                work = loop.run_in_executor(thread, engine.execute_claim, claim)
                try:
                    result = await asyncio.shield(work)
                except asyncio.CancelledError:
                    # A running task must finish or release its lease before this
                    # handler returns ownership of the run.
                    while not work.done():
                        try:
                            await asyncio.shield(work)
                        except asyncio.CancelledError:
                            continue
                        except Exception:
                            break
                    if not work.cancelled():
                        work.exception()
                    raise
                plan = result.plan
        return plan

    async def _patch_candidates(
        self, context: CodingRunExecutionContext, run: CodingRunRecord, task: Task,
        *, force_new: bool = False, budget_route: str = "coding_patch",
    ) -> tuple[FilePatch, ...]:
        assert run.proposal is not None and run.approval is not None
        paths = next(
            (
                scope.paths for scope in run.approval.approved_write_scopes
                if scope.task_id == task.task_id
            ),
            (),
        )
        if not paths:
            return ()
        prefix = _operation_prefix(run.run_id, CodingOperationKind.PATCH_GENERATION, task.task_id)
        binding = self._generation_fingerprint(run, task.task_id)
        attempts = _attempts(await context.list_operations(), prefix)
        if attempts:
            prior = attempts[-1]
            if prior.input_fingerprint != binding:
                raise DurableCodingError("patch generation inputs differ from the journal")
            if prior.status is CodingOperationStatus.SUCCEEDED and not force_new:
                patches = tuple(FilePatch(**value) for value in _payload(prior)["patches"])
                return self.orchestrator._validate_generated_patches(patches, paths)
            if prior.status is CodingOperationStatus.STARTED:
                await _retire(context, prior, "patch generation interrupted before commit")
            if (
                prior.status is CodingOperationStatus.FAILED
                and "failure" in _payload(prior)
                and not force_new
            ):
                raise _TaskFailure(_payload(prior)["failure"])
        started = await _start(
            context, CodingOperationKind.PATCH_GENERATION, prefix, binding, task_id=task.task_id
        )

        def generate() -> tuple[FilePatch, ...]:
            context.ensure_execution_allowed()
            coding_run_id = self.orchestrator._run_id(run.proposal.request)
            if coding_run_id is None:
                patches, _ = self.orchestrator._prepare_task_patches(
                    task, paths, run.proposal, run.approval
                )
            else:
                with coding_budget_context(coding_run_id, budget_route, task.task_id):
                    patches, _ = self.orchestrator._prepare_task_patches(
                        task, paths, run.proposal, run.approval
                    )
            return patches

        try:
            patches = await asyncio.to_thread(generate)
            finished = started.transition(
                CodingOperationStatus.SUCCEEDED,
                result={"patches": [asdict(item) for item in patches]},
            )
            # Check the serialized envelope as well as the decoded result limit.
            finished.to_json()
        except RunCancelledError:
            raise
        except Exception as exc:
            context.ensure_current()
            failure = f"{type(exc).__name__}: {exc}"[:1000]
            await context.save_operation(
                started.transition(CodingOperationStatus.FAILED, result={"failure": failure}),
                expected_version=started.version,
            )
            raise _TaskFailure(failure) from exc
        await context.save_operation(finished, expected_version=started.version)
        return patches

    async def _apply(
        self, context: CodingRunExecutionContext, run: CodingRunRecord,
        task: Task, index: int, patch: FilePatch, applier: ScopedPatchApplier,
        *, force_new: bool = False,
    ) -> None:
        assert run.proposal is not None and run.approval is not None
        prefix = _operation_prefix(
            run.run_id, CodingOperationKind.PATCH_APPLICATION, task.task_id, str(index)
        )
        operations = await context.list_operations()
        attempts = _attempts(operations, prefix)
        if attempts:
            prior = attempts[-1]
            if prior.status is CodingOperationStatus.SUCCEEDED and not force_new:
                return
            if prior.status in {CodingOperationStatus.STARTED, CodingOperationStatus.UNKNOWN}:
                recovered = await reconcile_interrupted_patch_in_workspace(
                    context, applier, prior.operation_id
                )
                if recovered.recovery_action is PatchRecoveryAction.COMPLETE_OPERATION:
                    return
                if recovered.recovery_action is PatchRecoveryAction.NEEDS_REVIEW:
                    raise TaskExecutionDeferred("patch evidence requires human review")
                await _retire(context, recovered.operation, "replacement did not occur")
            elif prior.status is CodingOperationStatus.INTENT:
                await _retire(context, prior, "patch never reached the mutation boundary")

        applied = self._applied(operations)
        changed_paths = {item["path"] for item in applied} | {patch.path}
        written = sum(item["bytes_written"] or 0 for item in applied)
        if (
            len(changed_paths) > applier.policy.max_changed_files
            or written + len(patch.replacement_content.encode("utf-8"))
            > applier.policy.max_total_written_bytes
        ):
            raise _TaskFailure("patch would exceed the durable run write budget")
        try:
            await apply_patch_durably(
                context, applier, patch, proposal=run.proposal, approval=run.approval,
                task_id=task.task_id, operation_id=f"{prefix}{len(attempts)}",
                execution_guard=context.ensure_execution_allowed,
            )
        except StaleFileContent as exc:
            current = await context.load_run()
            if current is not None and current.status is CodingRunStatus.EXECUTING:
                await context.save_run(
                    current.transition(
                        CodingRunStatus.NEEDS_REVIEW, phase="persisted_patch_input_changed"
                    ),
                    expected_version=current.version,
                )
            raise TaskExecutionDeferred("persisted patch input changed") from exc

    async def _validate(
        self,
        context: CodingRunExecutionContext,
        run: CodingRunRecord,
        *,
        validation_round: int = 0,
    ) -> str | None:
        assert run.proposal is not None and run.approval is not None
        runner = self.orchestrator.validation_runner
        for name in run.approval.approved_validation_profiles:
            prefix = _operation_prefix(run.run_id, CodingOperationKind.VALIDATION, name)
            attempts = _attempts(await context.list_operations(), prefix)
            operation_id = f"{prefix}{len(attempts)}"
            if validation_round < len(attempts):
                prior = attempts[validation_round]
                payload = _payload(prior)
                if "validation_result" in payload:
                    result = payload["validation_result"]
                    if result.get("status") != "passed":
                        return f"Validation profile {name!r} ended with {result.get('status')}."
                    continue
                if prior.status is not CodingOperationStatus.FAILED:
                    quiesced = False
                    if self.validation_quiesced is not None:
                        quiesced = await asyncio.to_thread(self.validation_quiesced, prior)
                    action = await reconcile_interrupted_validation(
                        context, runner, prior.operation_id, prior_process_quiesced=quiesced
                    )
                    if action is ValidationRecoveryAction.NEEDS_REVIEW:
                        raise CodingAgentError("validation process requires human review")
                    attempts = _attempts(await context.list_operations(), prefix)
                    operation_id = f"{prefix}{len(attempts)}"
            try:
                runner.approved_profile(name, proposal=run.proposal, approval=run.approval)
            except ValidationError as exc:
                return str(exc)[:1000]
            result = await run_validation_durably(
                context, runner, name, operation_id=operation_id,
                execution_guard=context.ensure_execution_allowed,
            )
            if result.status != "passed":
                return f"Validation profile {name!r} ended with {result.status}."
        return None

    async def _repair_after_validation(
        self,
        context: CodingRunExecutionContext,
        run: CodingRunRecord,
        plan: TaskPlan,
        failure: str,
    ) -> tuple[str | None, CodingRunRecord, list[dict[str, Any]]]:
        attempts: list[dict[str, Any]] = []
        if self.max_repair_attempts == 0:
            return failure, run, attempts
        assert run.proposal is not None and run.approval is not None
        runner = self.orchestrator.validation_runner
        latest_validation = next(
            (
                operation for operation in reversed(await context.list_operations())
                if operation.kind is CodingOperationKind.VALIDATION
                and "validation_result" in _payload(operation)
                and _payload(operation)["validation_result"].get("status") != "passed"
            ),
            None,
        )
        if latest_validation is None:
            return failure, run, attempts
        evidence = _payload(latest_validation)["validation_result"]
        profile_name = _payload(latest_validation).get("profile_name")
        try:
            approved_profiles = tuple(
                runner.approved_profile(
                    name, proposal=run.proposal, approval=run.approval,
                )
                for name in run.approval.approved_validation_profiles
            )
        except (ValidationError, TypeError):
            return failure, run, attempts
        if not approved_profiles or any(not profile.retry_safe for profile in approved_profiles):
            attempts.append({
                "attempt": 1, "status": "skipped",
                "reason": "all approved validation profiles must be marked retry-safe",
            })
            return failure, run, attempts

        safe_evidence = {
            "profile": profile_name,
            "status": evidence.get("status"),
            "exit_code": evidence.get("exit_code"),
            "timed_out": evidence.get("timed_out"),
            "stdout_truncated": evidence.get("stdout_truncated"),
            "stderr_truncated": evidence.get("stderr_truncated"),
            "diagnostic_output": (
                "omitted to avoid forwarding arbitrary command output to the model"
            ),
        }
        repair_context = (
            "A previously approved validation profile failed. Make a minimal corrective "
            "change within this task's already approved paths. Do not expand scope, change "
            "validation commands, or weaken acceptance criteria. Re-check the current file "
            "snapshots and preserve unrelated changes. Structured failure evidence: "
            + json.dumps(safe_evidence, sort_keys=True)
        )
        applier = self.orchestrator.patch_applier.for_run()
        for attempt_number in range(1, self.max_repair_attempts + 1):
            await asyncio.to_thread(context.ensure_execution_allowed)
            run = await context.save_run(
                run.transition(
                    CodingRunStatus.EXECUTING, phase=f"automatic_repair_{attempt_number}",
                ),
                expected_version=run.version,
            )
            changed = 0
            try:
                for task in plan.tasks[:3]:
                    if not any(
                        scope.task_id == task.task_id and scope.paths
                        for scope in run.approval.approved_write_scopes
                    ):
                        continue
                    repair_task = replace(
                        task,
                        title=f"Repair: {task.title}"[:200],
                        description=(task.description + "\n\n" + repair_context)[:6000],
                    )
                    patches = await self._patch_candidates(
                        context, run, repair_task, force_new=True, budget_route="coding_repair",
                    )
                    for index, patch in enumerate(patches):
                        await self._apply(
                            context, run, task, index, patch, applier, force_new=True,
                        )
                        changed += 1
            except _TaskFailure as exc:
                attempts.append({
                    "attempt": attempt_number, "status": "failed",
                    "reason": str(exc)[:500], "patches_applied": changed,
                })
                run = await context.save_run(
                    run.transition(CodingRunStatus.VALIDATING, phase="repair_failed"),
                    expected_version=run.version,
                )
                return str(exc)[:1000], run, attempts

            run = await context.save_run(
                run.transition(CodingRunStatus.VALIDATING, phase="repair_validation"),
                expected_version=run.version,
            )
            if changed == 0:
                attempts.append({
                    "attempt": attempt_number, "status": "no_change",
                    "reason": "repair generator produced no applicable patches",
                    "patches_applied": 0,
                })
                return "Automatic repair produced no changes.", run, attempts
            failure = await self._validate(
                context, run, validation_round=attempt_number,
            )
            attempts.append({
                "attempt": attempt_number,
                "status": "passed" if failure is None else "validation_failed",
                "patches_applied": changed,
                "validation_failure": failure,
            })
            if failure is None:
                return None, run, attempts
        return failure, run, attempts

    @staticmethod
    def _applied(operations: tuple[CodingOperationRecord, ...]) -> list[dict[str, Any]]:
        return [
            _payload(item) for item in operations
            if item.kind is CodingOperationKind.PATCH_APPLICATION
            and item.status is CodingOperationStatus.SUCCEEDED
        ]

    @staticmethod
    def _review_handoff(
        operations: tuple[CodingOperationRecord, ...], plan: TaskPlan
    ) -> dict[str, Any]:
        candidates: dict[tuple[str, int], FilePatch] = {}
        patches: list[dict[str, Any]] = []
        diff_bytes = 0
        for operation in operations:
            if operation.status is not CodingOperationStatus.SUCCEEDED:
                continue
            if operation.kind is CodingOperationKind.PATCH_GENERATION:
                assert operation.task_id is not None
                for index, item in enumerate(_payload(operation)["patches"]):
                    application_prefix = _operation_prefix(
                        operation.run_id, CodingOperationKind.PATCH_APPLICATION,
                        operation.task_id, str(index),
                    )
                    generation_attempt = int(operation.operation_id.rsplit(":", 1)[1])
                    candidates[(application_prefix, generation_attempt)] = FilePatch(**item)
                continue
            if operation.kind is not CodingOperationKind.PATCH_APPLICATION:
                continue
            evidence = _payload(operation)
            entry: dict[str, Any] = {
                "operation_id": operation.operation_id,
                "task_id": operation.task_id,
                "path": evidence["path"],
                "action": evidence["action"],
                "status": "unavailable",
            }
            patches.append(entry)
            application_prefix = operation.operation_id.rpartition(":")[0] + ":"
            application_attempt = int(operation.operation_id.rsplit(":", 1)[1])
            candidate = candidates.get((application_prefix, application_attempt))
            if candidate is None or candidate.path != entry["path"]:
                continue
            replacement_hash = hashlib.sha256(candidate.replacement_content.encode("utf-8"))
            if replacement_hash.hexdigest() != evidence["replacement_sha256"]:
                continue
            previous = candidate.expected_content
            previous_hash = None if previous is None else hashlib.sha256(
                previous.encode("utf-8")
            ).hexdigest()
            recorded_previous = evidence["previous_sha256"]
            if (previous is None) != (recorded_previous is None):
                continue
            entry["normalized_pre_image"] = previous_hash != recorded_previous
            diff = _render_patch_diff(candidate.path, previous, candidate.replacement_content)
            size = len(diff.encode("utf-8"))
            if not diff:
                entry["status"] = (
                    "byte_change_only" if entry["normalized_pre_image"] else "unchanged"
                )
            elif diff_bytes + size > _REVIEW_DIFF_LIMIT_BYTES:
                entry["status"] = "omitted_diff_limit"
            else:
                entry.update(status="included", diff=diff)
                diff_bytes += size
        return {
            "version": 1,
            "source": "operation_journal",
            "diff_bytes": diff_bytes,
            "diff_limit_bytes": _REVIEW_DIFF_LIMIT_BYTES,
            "patches": patches,
            "task_rationale": {
                task.task_id: task.description[:_REVIEW_NOTE_LIMIT] for task in plan.tasks
            },
        }

    @staticmethod
    def _review_assessment(
        plan: TaskPlan,
        validations: list[dict[str, Any]],
        review: dict[str, Any],
        failure_stage: str | None,
        failure: str | None,
        required_profiles: tuple[str, ...],
    ) -> dict[str, Any]:
        """Assess only persisted execution evidence; never claim semantic approval."""
        findings: list[dict[str, str]] = []
        incomplete = [
            task.task_id for task in plan.tasks if task.status is not TaskStatus.COMPLETED
        ]
        if incomplete:
            findings.append({
                "code": "task_incomplete",
                "severity": "blocking",
                "summary": f"{len(incomplete)} planned task(s) did not complete.",
            })
        results_by_profile = {
            item.get("profile_name"): item for item in validations
            if isinstance(item.get("profile_name"), str)
        }
        missing = [name for name in required_profiles if name not in results_by_profile]
        failed = [
            name for name in required_profiles
            if name in results_by_profile and results_by_profile[name].get("status") != "passed"
        ]
        if missing:
            findings.append({
                "code": "validation_missing",
                "severity": "blocking",
                "summary": f"{len(missing)} approved validation profile(s) have no result.",
            })
        if failed:
            findings.append({
                "code": "validation_failed",
                "severity": "blocking",
                "summary": f"{len(failed)} approved validation profile(s) did not pass.",
            })
        if failure:
            category = (
                "validation_failure" if failure_stage == "validation"
                else "execution_failure" if failure_stage == "task"
                else "preflight_failure"
            )
            findings.append({
                "code": category,
                "severity": "blocking",
                "summary": failure[:500],
            })
        unavailable = sum(
            patch.get("status") == "unavailable" for patch in review.get("patches", [])
        )
        omitted = sum(
            patch.get("status") == "omitted_diff_limit" for patch in review.get("patches", [])
        )
        if unavailable:
            findings.append({
                "code": "patch_evidence_unavailable",
                "severity": "high",
                "summary": f"Diff evidence is unavailable for {unavailable} applied patch(es).",
            })
        if omitted:
            findings.append({
                "code": "review_diff_limit",
                "severity": "warning",
                "summary": (
                    f"Diff evidence was omitted by the review size limit for "
                    f"{omitted} patch(es)."
                ),
            })
        blocking = any(item["severity"] in {"blocking", "high"} for item in findings)
        review.update({
            "mode": "deterministic_evidence",
            "verdict": "needs_attention" if blocking else (
                "ready_with_warnings" if findings else "ready_for_human_acceptance"
            ),
            "human_acceptance_required": True,
            "findings": findings,
            "evidence_summary": {
                "planned_tasks": len(plan.tasks),
                "completed_tasks": len(plan.tasks) - len(incomplete),
                "required_validation_profiles": len(required_profiles),
                "passed_validation_profiles": sum(
                    results_by_profile.get(name, {}).get("status") == "passed"
                    for name in required_profiles
                ),
                "reviewed_patch_count": len(review.get("patches", [])),
            },
        })
        return review

    async def _report(
        self, context: CodingRunExecutionContext, run: CodingRunRecord,
        plan: TaskPlan, failure_stage: str | None, failure: str | None,
    ) -> dict[str, Any]:
        assert run.proposal is not None and run.approval is not None
        operations = await context.list_operations()
        applied = self._applied(operations)
        validations = []
        for item in operations:
            if item.kind is CodingOperationKind.VALIDATION:
                result = _payload(item).get("validation_result")
                if result is not None:
                    result.pop("stdout", None)
                    result.pop("stderr", None)
                    validations.append({
                        **result,
                        "operation_id": item.operation_id,
                    })
        required_profiles = run.approval.approved_validation_profiles
        checked = {result["profile_name"] for result in validations}
        review = await asyncio.to_thread(self._review_handoff, operations, plan)
        review = self._review_assessment(
            plan, validations, review, failure_stage, failure, required_profiles,
        )
        return {
            "plan_id": run.proposal.plan.plan_id,
            "plan_fingerprint": run.proposal.fingerprint,
            "status": "failed" if failure else "succeeded",
            "task_outcomes": [
                {
                    "task_id": task.task_id,
                    "status": task.status.value,
                    "summary": task.result or task.error,
                }
                for task in plan.tasks
            ],
            "applied_patches": applied,
            "changed_paths": list(dict.fromkeys(patch["path"] for patch in applied)),
            "validation_results": validations,
            "skipped_validation_profiles": [
                name for name in (
                    run.approval.approved_validation_profiles
                    or run.proposal.permitted_validation_profiles
                ) if name not in checked
            ],
            "failure_stage": failure_stage,
            "failure_message": failure,
            "review": review,
            "git_operations_performed": False,
        }

    @staticmethod
    async def _finish_run(
        context: CodingRunExecutionContext, run: CodingRunRecord, report: dict[str, Any],
    ) -> dict[str, Any]:
        status = CodingRunStatus(report["status"])
        if run.status is not status:
            await context.save_run(run.transition(status), expected_version=run.version)
        return report


def create_sqlite_coding_dispatcher(
    database: str | Path,
    orchestrator: CodingAgentOrchestrator,
    *,
    repository_id: str,
    owner_id: str,
    lease_seconds: float = 30,
    retry_delay_seconds: float = 2,
    validation_quiesced: Callable[[CodingOperationRecord], bool] | None = None,
    execution_check: Callable[[CodingRunRecord], None] | None = None,
    max_repair_attempts: int = 1,
) -> DurableCodingRunDispatcher:
    """Wire one repository's durable Coding Agent to a single local SQLite database."""
    store = SQLiteCodingRunStore(database)
    handler = DurableCodingRunHandler(
        orchestrator, SQLiteTaskExecutionStore(database), repository_id=repository_id,
        task_lease_seconds=lease_seconds, validation_quiesced=validation_quiesced,
        execution_check=execution_check, max_repair_attempts=max_repair_attempts,
    )
    worker = AsyncCodingRunWorker(
        store=store, lease_store=SQLiteWorkerLeaseStore(database), handler=handler,
        owner_id=owner_id, lease_seconds=lease_seconds,
    )
    return DurableCodingRunDispatcher(
        queue=SQLiteRunQueue(database), store=store, worker=worker, owner_id=owner_id,
        queue_lease_seconds=lease_seconds, retry_delay_seconds=retry_delay_seconds,
    )
