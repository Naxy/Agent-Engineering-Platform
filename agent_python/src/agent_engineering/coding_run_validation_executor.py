"""Journal and recover allowlisted validation under the coding run lease."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime

from agent_engineering.coding_run_reconciliation import (
    ValidationRecoveryAction,
    decide_interrupted_validation_recovery,
)
from agent_engineering.coding_run_worker import CodingRunExecutionContext
from agent_engineering.container_validation import new_container_name
from agent_engineering.durable_coding import (
    CodingOperationKind,
    CodingOperationRecord,
    CodingOperationStatus,
    CodingRunStatus,
)
from agent_engineering.validation import ValidationProfile, ValidationResult, ValidationRunner

_PENDING = {
    CodingOperationStatus.INTENT,
    CodingOperationStatus.STARTED,
    CodingOperationStatus.UNKNOWN,
}
_JOURNAL_OUTPUT_CHARS = 65_536


def _profile_fingerprint(runner: ValidationRunner, profile: ValidationProfile) -> str:
    profile_config = asdict(profile)
    if profile.sandbox is None:
        # Preserve old fingerprints for durable local validation records.
        del profile_config["sandbox"]
    elif profile.sandbox.recovery_directory is None:
        del profile_config["sandbox"]["recovery_directory"]
    payload = {
        "workspace": str(runner.workspace.root),
        "profile": profile_config,
        "timeout": runner.policy.max_timeout_seconds,
        "output_limit": runner.policy.max_output_bytes,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


async def run_validation_durably(
    context: CodingRunExecutionContext,
    runner: ValidationRunner,
    profile_name: str,
    *,
    operation_id: str,
    execution_guard: Callable[[], None] | None = None,
) -> ValidationResult:
    """Run a journaled check, or return the previously recorded result for its ID."""
    run = await context.load_run()
    if run is None or run.proposal is None or run.approval is None:
        raise ValueError("durable validation requires a persisted proposal and approval")
    proposal, approval = run.proposal, run.approval
    profile = runner.approved_profile(profile_name, proposal=proposal, approval=approval)
    fingerprint = _profile_fingerprint(runner, profile)
    operations = await context.list_operations()
    existing = next((item for item in operations if item.operation_id == operation_id), None)
    if existing is not None:
        payload = json.loads(existing.result_json or "{}")
        if (
            existing.kind is CodingOperationKind.VALIDATION
            and existing.input_fingerprint == fingerprint
            and existing.status not in _PENDING
            and "validation_result" in payload
        ):
            return ValidationResult(
                **payload["validation_result"], command=(profile.executable, *profile.args)
            )
        raise ValueError("validation operation ID is already used or requires reconciliation")
    if run.status is not CodingRunStatus.VALIDATING:
        raise ValueError("durable validation requires a validating run")
    if any(
        item.kind is CodingOperationKind.VALIDATION and item.status in _PENDING
        for item in operations
    ):
        raise ValueError("reconcile the interrupted validation before starting a new operation")

    now = datetime.now(UTC)
    intent = CodingOperationRecord(
        operation_id=operation_id,
        run_id=context.run_id,
        task_id=None,
        kind=CodingOperationKind.VALIDATION,
        sequence=max((item.sequence for item in operations), default=-1) + 1,
        status=CodingOperationStatus.INTENT,
        input_fingerprint=fingerprint,
        result_json=None,
        version=0,
        created_at=now,
        updated_at=now,
    )
    await context.create_operation(intent)
    evidence = {"profile_name": profile.name, "retry_safe": profile.retry_safe}
    sandbox_name = None
    if profile.sandbox is not None:
        sandbox_name = new_container_name()
        evidence["isolation"] = {
            "backend": "docker", "container_name": sandbox_name, "image": profile.sandbox.image,
        }
    started = await context.save_operation(
        intent.transition(CodingOperationStatus.STARTED, result=evidence),
        expected_version=intent.version,
    )

    def execute() -> ValidationResult:
        context.ensure_current()
        if execution_guard is not None:
            execution_guard()
        if sandbox_name is not None:
            return runner.run(
                profile.name, proposal=proposal, approval=approval, sandbox_name=sandbox_name,
                execution_id=context.run_id, operation_id=operation_id,
            )
        return runner.run(profile.name, proposal=proposal, approval=approval)

    # Keep the worker context alive while a scheduled launch can still run.
    execution = asyncio.create_task(asyncio.to_thread(execute))
    try:
        result = await asyncio.shield(execution)
    except asyncio.CancelledError:
        await asyncio.gather(execution, return_exceptions=True)
        raise
    result = replace(
        result,
        stdout=result.stdout[:_JOURNAL_OUTPUT_CHARS],
        stderr=result.stderr[:_JOURNAL_OUTPUT_CHARS],
        stdout_truncated=result.stdout_truncated or len(result.stdout) > _JOURNAL_OUTPUT_CHARS,
        stderr_truncated=result.stderr_truncated or len(result.stderr) > _JOURNAL_OUTPUT_CHARS,
    )
    payload = asdict(result)
    del payload["command"]
    status = (
        CodingOperationStatus.SUCCEEDED
        if result.status == "passed"
        else CodingOperationStatus.FAILED
    )
    await context.save_operation(
        started.transition(status, result={**evidence, "validation_result": payload}),
        expected_version=started.version,
    )
    return result


async def reconcile_interrupted_validation(
    context: CodingRunExecutionContext,
    runner: ValidationRunner,
    operation_id: str,
    *,
    prior_process_quiesced: bool = False,
) -> ValidationRecoveryAction:
    """Persist a recovery decision using host evidence of process-tree quiescence."""
    if not isinstance(prior_process_quiesced, bool):
        raise TypeError("prior_process_quiesced must be a bool")
    operation = await context.load_operation(operation_id)
    if (
        operation is None
        or operation.run_id != context.run_id
        or operation.kind is not CodingOperationKind.VALIDATION
    ):
        raise ValueError("validation operation does not belong to this run")
    payload = json.loads(operation.result_json or "{}")
    if operation.status is CodingOperationStatus.FAILED and "recovery_action" in payload:
        return ValidationRecoveryAction(payload["recovery_action"])
    if operation.status not in _PENDING:
        raise ValueError("validation operation already has a terminal result")
    run = await context.load_run()
    if run is None or run.status not in {
        CodingRunStatus.VALIDATING, CodingRunStatus.INTERRUPTED, CodingRunStatus.NEEDS_REVIEW,
    }:
        raise ValueError("validation recovery requires an active or interrupted validation run")

    profile = runner.policy.profile_map.get(payload.get("profile_name"))
    if operation.status is CodingOperationStatus.INTENT:
        # Only a persisted STARTED record can authorize spawn.
        action = ValidationRecoveryAction.RETRY_AS_NEW_OPERATION
    else:
        action = decide_interrupted_validation_recovery(
            retry_safe=(
                profile is not None
                and profile.retry_safe
                and payload.get("retry_safe") is True
                and operation.input_fingerprint == _profile_fingerprint(runner, profile)
            ),
            prior_process_quiesced=prior_process_quiesced,
        )

    if action is ValidationRecoveryAction.NEEDS_REVIEW:
        if run.status is not CodingRunStatus.NEEDS_REVIEW:
            await context.save_run(
                run.transition(CodingRunStatus.NEEDS_REVIEW, phase="validation_recovery_review"),
                expected_version=run.version,
            )
        if operation.status is CodingOperationStatus.UNKNOWN:
            return action
        status = CodingOperationStatus.UNKNOWN
    else:
        status = CodingOperationStatus.FAILED
    await context.save_operation(
        operation.transition(status, result={**payload, "recovery_action": action.value}),
        expected_version=operation.version,
    )
    return action
