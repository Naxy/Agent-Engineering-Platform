from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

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
    reconcile_interrupted_patch_in_workspace,
)
from agent_engineering.coding_run_reconciliation import PatchRecoveryAction
from agent_engineering.durable_coding import CodingRunRecord, CodingRunStatus
from agent_engineering.patch_application import (
    FilePatch,
    PatchApplicationError,
    ScopedPatchApplier,
)
from agent_engineering.repository_workspace import LocalRepositoryWorkspace, WorkspacePolicy
from agent_engineering.task_planning import Task, TaskPlan
from agent_engineering.workspace_mutation import WorkspaceMutationBusy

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
    _, target, context, proposal, approval, applier, patch = setup(tmp_path)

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
    _, _, context, proposal, approval, applier, patch = setup(tmp_path)
    original_apply = applier._apply_locked

    def apply_then_crash(*args, **kwargs):
        original_apply(*args, **kwargs)
        raise RuntimeError("simulated crash after atomic replace")

    monkeypatch.setattr(applier, "_apply_locked", apply_then_crash)
    with pytest.raises(RuntimeError, match="simulated crash"):
        asyncio.run(apply_patch_durably(
            context, applier, patch,
            proposal=proposal, approval=approval,
            task_id="implement", operation_id="patch-crash",
        ))

    interrupted = context.operations[0]
    assert interrupted.status.value == "unknown"
    other = tmp_path / "other-repo"
    other.mkdir()
    wrong_applier = ScopedPatchApplier(LocalRepositoryWorkspace(other))
    with pytest.raises(ValueError, match="different workspace"):
        asyncio.run(reconcile_interrupted_patch_in_workspace(
            context, wrong_applier, interrupted.operation_id
        ))
    recovered = asyncio.run(reconcile_interrupted_patch_in_workspace(
        context, applier, interrupted.operation_id
    ))

    assert recovered.operation.status.value == "succeeded"
    assert recovered.recovery_action is PatchRecoveryAction.COMPLETE_OPERATION
    assert json.loads(recovered.operation.result_json)["recovered"] is True


def test_unapplied_interrupted_patch_requires_a_new_operation(tmp_path):
    _, target, context, proposal, approval, applier, patch = setup(tmp_path)

    def fail_before_apply(*args, **kwargs):
        raise RuntimeError("simulated failure before mutation")

    applier._apply_locked = fail_before_apply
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

    applier._apply_locked = fail_before_apply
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
    with pytest.raises(PatchApplicationError):
        applier.observe_sha256("../outside.py")


def test_process_exit_releases_workspace_mutation_lock(tmp_path):
    root, target, context, proposal, approval, applier, patch = setup(tmp_path)
    ready = tmp_path / "locked"
    code = """
import sys
import time
from pathlib import Path
from agent_engineering.workspace_mutation import workspace_mutation

with workspace_mutation(Path(sys.argv[1])):
    Path(sys.argv[2]).touch()
    time.sleep(30)
"""
    source = Path(__file__).resolve().parents[1] / "agent_python" / "src"
    child = subprocess.Popen(
        [sys.executable, "-c", code, str(root), str(ready)],
        env={**os.environ, "PYTHONPATH": str(source)},
    )
    try:
        async def wait_until_locked():
            async with asyncio.timeout(10):
                while not ready.exists():
                    assert child.poll() is None
                    await asyncio.sleep(0.02)

        asyncio.run(wait_until_locked())
        kwargs = dict(proposal=proposal, approval=approval, task_id="implement")
        with pytest.raises(WorkspaceMutationBusy):
            applier.apply(patch, **kwargs)
        with pytest.raises(WorkspaceMutationBusy):
            asyncio.run(apply_patch_durably(
                context, applier, patch, operation_id="patch", **kwargs
            ))
        with pytest.raises(WorkspaceMutationBusy):
            asyncio.run(reconcile_interrupted_patch_in_workspace(context, applier, "patch"))
        assert not context.operations
        assert target.read_text(encoding="utf-8") == "value = 1\n"
    finally:
        child.kill()
        child.wait(timeout=10)
    result = asyncio.run(apply_patch_durably(
        context, applier, patch, operation_id="patch", **kwargs
    ))
    assert result.operation.status.value == "succeeded"
    assert target.read_text(encoding="utf-8") == "value = 2\n"
