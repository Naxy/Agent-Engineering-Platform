"""Lease-fenced durable execution and recovery for approved file patches."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agent_engineering.coding_plan import CodingPlanProposal, PlanApproval
from agent_engineering.coding_run_reconciliation import (
    PatchRecoveryAction,
    reconcile_patch_hashes,
)
from agent_engineering.coding_run_worker import CodingRunExecutionContext
from agent_engineering.durable_coding import (
    CodingOperationKind,
    CodingOperationRecord,
    CodingOperationStatus,
    CodingRunStatus,
)
from agent_engineering.patch_application import (
    FilePatch,
    PatchApplicationResult,
    ScopedPatchApplier,
)
from agent_engineering.workspace_mutation import workspace_mutation


@dataclass(frozen=True, slots=True)
class DurablePatchExecution:
    """Result of a patch execution or interrupted-operation reconciliation."""

    operation: CodingOperationRecord
    result: PatchApplicationResult | None
    recovery_action: PatchRecoveryAction | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _fingerprint(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


async def apply_patch_durably(
    context: CodingRunExecutionContext,
    applier: ScopedPatchApplier,
    patch: FilePatch,
    *,
    proposal: CodingPlanProposal,
    approval: PlanApproval,
    task_id: str,
    operation_id: str,
    execution_guard: Callable[[], None] | None = None,
) -> DurablePatchExecution:
    """Persist intent and STARTED before applying a patch; preserve crash evidence.

    The STARTED record's result_json temporarily carries immutable intent evidence.
    A terminal transition replaces it with the observed execution result.
    """
    with workspace_mutation(applier.workspace.root):
        run = await context.load_run()
        if run is None or run.status is not CodingRunStatus.EXECUTING:
            raise ValueError("durable patch application requires an executing run")
        if run.proposal != proposal or run.approval != approval:
            raise ValueError("proposal and approval must match the persisted run")

        preview = applier.preview(
            patch, proposal=proposal, approval=approval, task_id=task_id
        )
        evidence = {
            "workspace_root": str(applier.workspace.root),
            "path": preview.path,
            "expected_sha256": preview.previous_sha256,
            "replacement_sha256": preview.replacement_sha256,
            "bytes_written": len(patch.replacement_content.encode("utf-8")),
            "action": preview.action,
        }
        fingerprint = _fingerprint(evidence)
        operations = await context.list_operations()
        sequence = max((item.sequence for item in operations), default=-1) + 1
        timestamp = _now()
        intent = CodingOperationRecord(
            operation_id=operation_id,
            run_id=context.run_id,
            task_id=task_id,
            kind=CodingOperationKind.PATCH_APPLICATION,
            sequence=sequence,
            status=CodingOperationStatus.INTENT,
            input_fingerprint=fingerprint,
            result_json=None,
            version=0,
            created_at=timestamp,
            updated_at=timestamp,
        )
        await context.create_operation(intent)
        context.ensure_current()
        started = intent.transition(
            CodingOperationStatus.STARTED, result={"intent": evidence}, now=_now()
        )
        started = await context.save_operation(started, expected_version=intent.version)

        if execution_guard is not None:
            await asyncio.to_thread(execution_guard)
        context.ensure_current()
        try:
            result = applier._apply_locked(
                patch, proposal=proposal, approval=approval, task_id=task_id
            )
            context.ensure_current()
        except Exception as exc:
            unknown = started.transition(
                CodingOperationStatus.UNKNOWN,
                result={
                    "intent": evidence,
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:1000],
                },
                now=_now(),
            )
            # If ownership was lost, this fenced write intentionally fails and leaves
            # STARTED as durable evidence for the next owner to reconcile.
            await context.save_operation(unknown, expected_version=started.version)
            raise

        succeeded = started.transition(
            CodingOperationStatus.SUCCEEDED,
            result={
                "path": result.path,
                "action": result.action,
                "previous_sha256": result.previous_sha256,
                "replacement_sha256": result.replacement_sha256,
                "bytes_written": result.bytes_written,
                "recovered": False,
            },
            now=_now(),
        )
        persisted = await context.save_operation(succeeded, expected_version=started.version)
        return DurablePatchExecution(operation=persisted, result=result)


async def reconcile_interrupted_patch(
    context: CodingRunExecutionContext,
    operation_id: str,
    *,
    observed_sha256: str | None,
) -> DurablePatchExecution:
    """Reconcile a STARTED/UNKNOWN patch using a caller-observed target hash.

    The caller must obtain observed_sha256 from the approved workspace using a
    symlink-safe read. This function never reads or mutates workspace files.
    """
    operation = await context.load_operation(operation_id)
    if (
        operation is None
        or operation.run_id != context.run_id
        or operation.kind is not CodingOperationKind.PATCH_APPLICATION
    ):
        raise ValueError("patch operation does not exist")
    if operation.status not in {
        CodingOperationStatus.STARTED,
        CodingOperationStatus.UNKNOWN,
    }:
        raise ValueError("only started or unknown patch operations can be reconciled")

    payload = json.loads(operation.result_json or "{}")
    evidence = payload.get("intent")
    if not isinstance(evidence, dict):
        raise ValueError("patch operation is missing persisted intent evidence")
    if _fingerprint(evidence) != operation.input_fingerprint:
        raise ValueError("patch intent evidence does not match the persisted fingerprint")
    decision = reconcile_patch_hashes(
        expected_sha256=evidence.get("expected_sha256"),
        replacement_sha256=evidence["replacement_sha256"],
        observed_sha256=observed_sha256,
    )
    result_payload = {
        "intent": evidence,
        "observed_sha256": observed_sha256,
        "reconciliation": decision.state.value,
    }

    if decision.action is PatchRecoveryAction.COMPLETE_OPERATION:
        completed = operation.transition(
            CodingOperationStatus.SUCCEEDED,
            result={
                **result_payload,
                "path": evidence["path"],
                "action": evidence["action"],
                "previous_sha256": evidence["expected_sha256"],
                "replacement_sha256": evidence["replacement_sha256"],
                "bytes_written": evidence.get("bytes_written"),
                "recovered": True,
            },
            now=_now(),
        )
        saved = await context.save_operation(completed, expected_version=operation.version)
        return DurablePatchExecution(saved, None, decision.action)

    if operation.status is CodingOperationStatus.STARTED:
        unknown = operation.transition(
            CodingOperationStatus.UNKNOWN, result=result_payload, now=_now()
        )
        operation = await context.save_operation(unknown, expected_version=operation.version)

    if decision.action is PatchRecoveryAction.NEEDS_REVIEW:
        run = await context.load_run()
        if run is not None and run.status is CodingRunStatus.EXECUTING:
            needs_review = run.transition(
                CodingRunStatus.NEEDS_REVIEW,
                phase="patch_reconciliation_conflict",
                now=_now(),
            )
            await context.save_run(needs_review, expected_version=run.version)

    return DurablePatchExecution(operation, None, decision.action)


async def reconcile_interrupted_patch_in_workspace(
    context: CodingRunExecutionContext,
    applier: ScopedPatchApplier,
    operation_id: str,
) -> DurablePatchExecution:
    """Observe a journal-bound target through the applier's safe path resolver."""
    with workspace_mutation(applier.workspace.root):
        operation = await context.load_operation(operation_id)
        if (
            operation is None
            or operation.run_id != context.run_id
            or operation.kind is not CodingOperationKind.PATCH_APPLICATION
        ):
            raise ValueError("patch operation does not exist")
        payload = json.loads(operation.result_json or "{}")
        evidence = payload.get("intent")
        if not isinstance(evidence, dict) or not isinstance(evidence.get("path"), str):
            raise ValueError("patch operation is missing persisted target-path evidence")
        if _fingerprint(evidence) != operation.input_fingerprint:
            raise ValueError("patch intent evidence does not match the persisted fingerprint")
        root = evidence.get("workspace_root")
        if root is not None and root != str(applier.workspace.root):
            raise ValueError("patch operation belongs to a different workspace")
        observed = applier.observe_sha256(evidence["path"])
        return await reconcile_interrupted_patch(
            context, operation_id, observed_sha256=observed
        )
