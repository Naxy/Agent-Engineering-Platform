from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime

import pytest

from agent_engineering.coding_plan import (
    CodingPlanProposal,
    CodingTaskRequest,
    InMemoryPlanApprovalStore,
    PlanApprovalService,
    TaskWriteScope,
)
from agent_engineering.coding_run_patch_executor import (
    apply_patch_durably,
    reconcile_interrupted_patch,
    reconcile_interrupted_patch_in_workspace,
)
from agent_engineering.coding_run_reconciliation import PatchRecoveryAction
from agent_engineering.durable_coding import (
    CodingOperationRecord,
    CodingRunRecord,
    CodingRunStatus,
)
from agent_engineering.patch_application import (\n    FilePatch,\n    PatchApplicationError,\n    ScopedPatchApplier,\n)
from agent_engineering.repository_workspace import LocalRepositoryWorkspace, WorkspacePolicy
from agent_engineering.task_planning import Task, TaskPlan


NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


class MemoryExecutionContext:
    def __init__(self, run):
        self.run_id = run.run_id
        self.run = run
        self.operations = []
        self.current = True

    def ensure_current(self):
        if not self.current:
            raise RuntimeError("lease lost")

    async def load_run(self):
        return self.run

    async def save_run(self, record, *, expected_version):
        assert self.run.version == expected_version
        self.run = record
        return record

    async def list_operations(self):
        return tuple(self.operations)

    async def load_operation(self, operation_id):
        return next((item for item in self.operations if item.operation_id == operation_id), None)

    async def create_operation(self, record):
        self.operations.append(record)
        return record

    async def save_operation(self, record, *, expected_version):
        index = next(
            i for i, item in enumerate(self.operations)
            if item.operation_id == record.operation_id
        )
        assert self.operations[index].version == expected_version
        self.operations[index] = record
        return record


def setup(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    target = root / "src" / "app.py"
    target.write_text("value = 1\n", encoding="utf-8")
    workspace = LocalRepositoryWorkspace(root, WorkspacePolicy())
    scopes = (TaskWriteScope("implement", ("src/app.py",)),)
    request = CodingTaskRequest("repo-1", "Update app")
    proposal = CodingPlanProposal(
        request=request,
        plan=TaskPlan(
            plan_id="plan-1",
            goal="Update app",
            tasks=(Task(
                "implement", "Implement", "Update app",
                acceptance_criteria=("App is updated",),
            ),),
        ),
        write_scopes=scopes,
        permitted_validation_profiles=("pytest",),
    )
    approval = PlanApprovalService(
        InMemoryPlanApprovalStore(), clock=lambda: NOW
    ).approve(
        proposal,
        approved_by="owner",
        approved_write_scopes=scopes,
        approved_validation_profiles=("pytest",),
    )
    run = CodingRunRecord(
        run_id="run-1",
        repository_id="repo-1",
        request=request,
        proposal=proposal,
        approval=approval,
        status=CodingRunStatus.EXECUTING,
        phase="executing",
        version=3,
        created_at=NOW,
        updated_at=NOW,
    )
    return (
        root,
        target,
        MemoryExecutionContext(run),
        proposal,
        approval,
        ScopedPatchApplier(workspace),
        FilePatch("src/app.py", "value = 1\n", "value = 2\n"),
    )


def test_durable_patch_persists_intent_started_and_success(tmp_path):
    root, target, context, proposal, approval, applier, patch = setup(tmp_path)

    result = asyncio.run(apply_patch_durably(
        context, applier, patch,
        proposal=proposal, approval=approval,
        task_id="implement", operation_id="patch-1",
    ))

    assert target.read_text(encoding="utf-8") == "value = 2\n"
    assert result.operation.status.value == "succeeded"
    assert result.operation.sequence == 0
    assert result.operation.version == 2
    assert result.operation.result_json is not None


def test_patch_applied_then_crash_is_reconciled_as_success(tmp_path, monkeypatch):
    _, target, context, proposal, approval, applier, patch = setup(tmp_path)
    original_apply = applier.apply

    def apply_then_crash(*args, **kwargs):
        original_apply(*args, **kwargs)
        raise RuntimeError("simulated crash after atomic replace")

    monkeypatch.setattr(applier, "apply", apply_then_crash)
    with pytest.raises(RuntimeError, match="simulated crash"):
        asyncio.run(apply_patch_durably(
            context, applier, patch,
            proposal=proposal, approval=approval,
            task_id="implement", operation_id="patch-crash",
        ))

    interrupted = context.operations[0]
    assert interrupted.status.value == "unknown"
    recovered = asyncio.run(reconcile_interrupted_patch_in_workspace(
        context, applier, interrupted.operation_id
    ))

    assert recovered.operation.status.value == "succeeded"
    assert recovered.recovery_action is PatchRecoveryAction.COMPLETE_OPERATION
    assert '"recovered":true' in recovered.operation.result_json


def test_unapplied_interrupted_patch_requires_a_new_operation(tmp_path):
    _, target, context, proposal, approval, applier, patch = setup(tmp_path)

    def fail_before_apply(*args, **kwargs):
        raise RuntimeError("simulated failure before mutation")

    applier.apply = fail_before_apply
    with pytest.raises(RuntimeError):
        asyncio.run(apply_patch_durably(
            context, applier, patch,
            proposal=proposal, approval=approval,
            task_id="implement", operation_id="patch-not-applied",
        ))

    recovered = asyncio.run(reconcile_interrupted_patch_in_workspace(
        context, applier, "patch-not-applied"
    ))

    assert recovered.operation.status.value == "unknown"
    assert recovered.recovery_action is PatchRecoveryAction.RETRY_AS_NEW_OPERATION
    assert target.read_text(encoding="utf-8") == "value = 1\n"


def test_conflicting_workspace_state_moves_run_to_needs_review(tmp_path):
    _, target, context, proposal, approval, applier, patch = setup(tmp_path)

    def fail_before_apply(*args, **kwargs):
        raise RuntimeError("simulated interrupted operation")

    applier.apply = fail_before_apply
    with pytest.raises(RuntimeError):
        asyncio.run(apply_patch_durably(
            context, applier, patch,
            proposal=proposal, approval=approval,
            task_id="implement", operation_id="patch-conflict",
        ))

    target.write_text("human edit\n", encoding="utf-8")
    recovered = asyncio.run(reconcile_interrupted_patch_in_workspace(
        context, applier, "patch-conflict"
    ))

    assert recovered.recovery_action is PatchRecoveryAction.NEEDS_REVIEW
    assert context.run.status is CodingRunStatus.NEEDS_REVIEW



def test_observe_sha256_uses_workspace_policy_and_handles_missing_file(tmp_path):
    _, target, _, _, _, applier, _ = setup(tmp_path)
    expected = hashlib.sha256(target.read_bytes()).hexdigest()
    assert applier.observe_sha256("src/app.py") == expected
    assert applier.observe_sha256("src/missing.py") is None
    with pytest.raises(Exception):
        applier.observe_sha256("../outside.py")
