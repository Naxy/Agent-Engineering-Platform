from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from agent_engineering.coding_plan import (
    CodingPlanProposal,
    CodingTaskRequest,
    PlanApproval,
    TaskWriteScope,
)
from agent_engineering.durable_coding import (
    CodingOperationKind,
    CodingOperationRecord,
    CodingOperationStatus,
    CodingRunRecord,
    CodingRunStatus,
    DurableCodingError,
)
from agent_engineering.task_planning import Task, TaskPlan

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def make_proposal():
    request = CodingTaskRequest("repo-1", "Implement a feature", "Bounded repository context")
    plan = TaskPlan(
        plan_id="plan-1", goal=request.goal,
        tasks=(
            Task("inspect", "Inspect", "Inspect sources",
                 acceptance_criteria=("Relevant sources are identified",)),
            Task("implement", "Implement", "Implement feature",
                 dependencies=("inspect",),
                 acceptance_criteria=("Feature is implemented",)),
        ),
    )
    return CodingPlanProposal(
        request=request, plan=plan,
        write_scopes=(TaskWriteScope("implement", ("src/app.py",)),),
        permitted_validation_profiles=("pytest", "ruff"),
    )


def make_approval(proposal):
    return PlanApproval(
        plan_id=proposal.plan.plan_id, plan_version=proposal.plan.version,
        plan_fingerprint=proposal.fingerprint, approved_by="project-owner",
        approved_at=NOW,
        approved_write_scopes=(TaskWriteScope("implement", ("src/app.py",)),),
        approved_validation_profiles=("pytest",),
    )


def make_run(*, status=CodingRunStatus.QUEUED, approval=None):
    request = CodingTaskRequest("repo-1", "Implement a feature", "Bounded repository context")
    proposal = (
        make_proposal()
        if status not in {CodingRunStatus.QUEUED, CodingRunStatus.PREPARING}
        else None
    )
    return CodingRunRecord(
        run_id="run-1", repository_id="repo-1", request=request,
        proposal=proposal, approval=approval, status=status, phase=status.value,
        version=0, created_at=NOW, updated_at=NOW,
    )


def test_coding_run_round_trip_preserves_exact_proposal_and_approval_snapshot():
    proposal = make_proposal()
    approval = make_approval(proposal)
    record = make_run(status=CodingRunStatus.APPROVED, approval=approval)
    restored = CodingRunRecord.from_json(record.to_json())
    assert restored == record
    assert restored.proposal.fingerprint == proposal.fingerprint
    assert restored.approval == approval
    assert restored.approval.approved_by == "project-owner"


def test_queued_run_round_trip_without_generated_proposal():
    proposal = make_proposal()
    record = CodingRunRecord(
        run_id="run-queued", repository_id="repo-1", request=proposal.request,
        proposal=None, approval=None, status=CodingRunStatus.QUEUED, phase="queued",
        version=0, created_at=NOW, updated_at=NOW,
    )
    assert CodingRunRecord.from_json(record.to_json()) == record


def test_run_constructor_rejects_proposal_before_awaiting_approval():
    proposal = make_proposal()
    with pytest.raises(DurableCodingError, match="cannot contain a proposal"):
        CodingRunRecord(
            run_id="run-early-proposal", repository_id="repo-1",
            request=proposal.request, proposal=proposal, approval=None,
            status=CodingRunStatus.QUEUED, phase="queued", version=0,
            created_at=NOW, updated_at=NOW,
        )


def test_run_constructor_rejects_approval_before_approved_state():
    proposal = make_proposal()
    approval = make_approval(proposal)
    with pytest.raises(DurableCodingError, match="cannot contain an approval"):
        CodingRunRecord(
            run_id="run-early-approval", repository_id="repo-1",
            request=proposal.request, proposal=proposal, approval=approval,
            status=CodingRunStatus.AWAITING_APPROVAL, phase="awaiting_approval",
            version=0, created_at=NOW, updated_at=NOW,
        )


def test_run_rejects_approval_not_bound_to_exact_proposal_fingerprint():
    proposal = make_proposal()
    approval = make_approval(proposal)
    changed = CodingPlanProposal(
        request=proposal.request,
        plan=TaskPlan(plan_id=proposal.plan.plan_id, goal="Changed", tasks=proposal.plan.tasks),
        write_scopes=proposal.write_scopes,
        permitted_validation_profiles=proposal.permitted_validation_profiles,
    )
    with pytest.raises(DurableCodingError, match="fingerprint"):
        CodingRunRecord(
            run_id="run-1", repository_id="repo-1", request=proposal.request,
            proposal=changed, approval=approval, status=CodingRunStatus.APPROVED,
            phase="approved", version=0, created_at=NOW, updated_at=NOW,
        )


def test_run_rejects_repository_identity_mismatch():
    proposal = make_proposal()
    with pytest.raises(DurableCodingError, match="repository_id"):
        CodingRunRecord(
            run_id="run-1", repository_id="another-repo", request=proposal.request,
            proposal=proposal, approval=None, status=CodingRunStatus.QUEUED,
            phase="queued", version=0, created_at=NOW, updated_at=NOW,
        )


def test_run_rejects_unsupported_schema_and_unknown_fields():
    record = make_run()
    payload = json.loads(record.to_json())
    payload["schema_version"] = 999
    with pytest.raises(DurableCodingError, match="schema_version"):
        CodingRunRecord.from_json(json.dumps(payload))
    payload = json.loads(record.to_json())
    payload["surprise"] = True
    with pytest.raises(DurableCodingError, match="unsupported"):
        CodingRunRecord.from_json(json.dumps(payload))


def test_run_rejects_duplicate_json_keys_and_naive_timestamps():
    with pytest.raises(DurableCodingError, match="duplicate"):
        CodingRunRecord.from_json('{"schema_version":1,"schema_version":1}')
    payload = json.loads(make_run().to_json())
    payload["created_at"] = "2026-12-03T12:00:00"
    with pytest.raises(DurableCodingError, match="timezone-aware"):
        CodingRunRecord.from_json(json.dumps(payload))


def test_run_transition_cannot_replace_persisted_proposal_or_approval():
    proposal = make_proposal()
    approval = make_approval(proposal)
    record = make_run()
    preparing = record.transition(CodingRunStatus.PREPARING, now=NOW)
    awaiting = preparing.transition(
        CodingRunStatus.AWAITING_APPROVAL, proposal=proposal, now=NOW,
    )
    approved = awaiting.transition(
        CodingRunStatus.APPROVED, approval=approval, now=NOW,
    )

    replacement = CodingPlanProposal(
        request=proposal.request,
        plan=TaskPlan(
            plan_id=proposal.plan.plan_id,
            goal="A different approved goal",
            tasks=proposal.plan.tasks,
        ),
        write_scopes=proposal.write_scopes,
        permitted_validation_profiles=proposal.permitted_validation_profiles,
    )
    replacement_approval = make_approval(replacement)
    with pytest.raises(DurableCodingError, match="proposal snapshot cannot be replaced"):
        approved.transition(
            CodingRunStatus.EXECUTING,
            proposal=replacement,
            approval=replacement_approval,
            now=NOW,
        )

    changed_approval = PlanApproval(
        plan_id=approval.plan_id,
        plan_version=approval.plan_version,
        plan_fingerprint=approval.plan_fingerprint,
        approved_by="another-reviewer",
        approved_at=approval.approved_at,
        approved_write_scopes=approval.approved_write_scopes,
        approved_validation_profiles=approval.approved_validation_profiles,
    )
    with pytest.raises(DurableCodingError, match="approval snapshot cannot be replaced"):
        approved.transition(
            CodingRunStatus.EXECUTING,
            approval=changed_approval,
            now=NOW,
        )


def test_run_transition_cannot_attach_approval_before_approved_state():
    proposal = make_proposal()
    record = make_run()
    preparing = record.transition(CodingRunStatus.PREPARING, now=NOW)
    with pytest.raises(DurableCodingError, match="only be introduced"):
        preparing.transition(
            CodingRunStatus.AWAITING_APPROVAL,
            proposal=proposal,
            approval=make_approval(proposal),
            now=NOW,
        )


def test_run_state_machine_requires_persisted_approval_and_increments_version():
    record = make_run()
    with pytest.raises(DurableCodingError, match="invalid coding run transition"):
        record.transition(CodingRunStatus.EXECUTING, now=NOW)
    proposal = make_proposal()
    preparing = record.transition(CodingRunStatus.PREPARING, now=NOW)
    awaiting = preparing.transition(
        CodingRunStatus.AWAITING_APPROVAL, proposal=proposal, now=NOW,
    )
    with pytest.raises(DurableCodingError, match="requires a persisted approval"):
        awaiting.transition(CodingRunStatus.APPROVED, now=NOW)
    approved = awaiting.transition(
        CodingRunStatus.APPROVED, approval=make_approval(proposal), now=NOW,
    )
    executing = approved.transition(CodingRunStatus.EXECUTING, now=NOW)
    assert executing.version == 4
    assert executing.status == CodingRunStatus.EXECUTING


def test_operation_journal_round_trip_and_unknown_outcome_reconciliation():
    entry = CodingOperationRecord(
        operation_id="run-1:implement:patch-application:0", run_id="run-1",
        task_id="implement", kind=CodingOperationKind.PATCH_APPLICATION, sequence=0,
        status=CodingOperationStatus.INTENT, input_fingerprint="sha256:abc",
        result_json=None, version=0, created_at=NOW, updated_at=NOW,
    )
    started = entry.transition(CodingOperationStatus.STARTED, now=NOW)
    unknown = started.transition(CodingOperationStatus.UNKNOWN, now=NOW)
    reconciled = unknown.transition(
        CodingOperationStatus.SUCCEEDED, result={"replacement_sha256": "abc"}, now=NOW,
    )
    assert CodingOperationRecord.from_json(reconciled.to_json()) == reconciled
    assert json.loads(reconciled.result_json) == {"replacement_sha256": "abc"}
    assert reconciled.version == 3


def test_operation_journal_rejects_illegal_transition_and_success_without_evidence():
    entry = CodingOperationRecord(
        operation_id="op-1", run_id="run-1", task_id=None,
        kind=CodingOperationKind.PLAN_GENERATION, sequence=0,
        status=CodingOperationStatus.INTENT, input_fingerprint="sha256:input",
        result_json=None, version=0, created_at=NOW, updated_at=NOW,
    )
    with pytest.raises(DurableCodingError, match="requires a result"):
        entry.transition(CodingOperationStatus.SUCCEEDED, now=NOW)
    failed = entry.transition(CodingOperationStatus.FAILED, now=NOW)
    with pytest.raises(DurableCodingError, match="invalid operation transition"):
        failed.transition(CodingOperationStatus.STARTED, now=NOW)


def test_operation_journal_rejects_non_standard_json_numeric_constants():
    with pytest.raises(DurableCodingError, match="non-standard JSON numeric constant"):
        CodingOperationRecord(
            operation_id="op-nan", run_id="run-1", task_id=None,
            kind=CodingOperationKind.PLAN_GENERATION, sequence=0,
            status=CodingOperationStatus.INTENT, input_fingerprint="sha256:input",
            result_json='{"value": NaN}', version=0,
            created_at=NOW, updated_at=NOW,
        )


def test_operation_journal_rejects_unknown_fields_and_non_object_result():
    entry = CodingOperationRecord(
        operation_id="op-1", run_id="run-1", task_id=None,
        kind=CodingOperationKind.PLAN_GENERATION, sequence=0,
        status=CodingOperationStatus.INTENT, input_fingerprint="sha256:input",
        result_json=None, version=0, created_at=NOW, updated_at=NOW,
    )
    payload = json.loads(entry.to_json())
    payload["extra"] = "not supported"
    with pytest.raises(DurableCodingError, match="unsupported"):
        CodingOperationRecord.from_json(json.dumps(payload))
    with pytest.raises(DurableCodingError, match="object"):
        CodingOperationRecord(
            operation_id="op-2", run_id="run-1", task_id=None,
            kind=CodingOperationKind.PLAN_GENERATION, sequence=0,
            status=CodingOperationStatus.INTENT, input_fingerprint="sha256:input",
            result_json='["not", "an", "object"]', version=0,
            created_at=NOW, updated_at=NOW,
        )


@pytest.mark.parametrize(
    ("status", "approval"),
    [
        (CodingRunStatus.QUEUED, None),
        (CodingRunStatus.AWAITING_APPROVAL, None),
        (CodingRunStatus.APPROVED, make_approval(make_proposal())),
        (CodingRunStatus.EXECUTING, make_approval(make_proposal())),
        (CodingRunStatus.VALIDATING, make_approval(make_proposal())),
    ],
)
def test_coding_run_can_transition_to_terminal_cancelled(status, approval):
    record = make_run(status=status, approval=approval)
    cancelled = record.transition(CodingRunStatus.CANCELLED, now=NOW)
    assert cancelled.status is CodingRunStatus.CANCELLED
    assert cancelled.phase == "cancelled"
    with pytest.raises(DurableCodingError, match="invalid coding run transition"):
        cancelled.transition(CodingRunStatus.EXECUTING, now=NOW)
