from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

import agent_engineering.engineering_handoff as handoff_module
from agent_engineering.coding_agent import CodingRunReport
from agent_engineering.coding_plan import (
    CodingPlanProposal,
    CodingTaskRequest,
    PlanApproval,
    TaskWriteScope,
)
from agent_engineering.engineering_handoff import (
    EngineeringHandoffCoordinator,
    EngineeringHandoffError,
)
from agent_engineering.multi_agent import MultiAgentReport
from agent_engineering.task_execution_store import SQLiteTaskExecutionStore
from agent_engineering.task_planning import Task, TaskPlan


class _CodingOrchestrator:
    def __init__(self):
        self.calls = []
        self.validation_runner = _ValidationRunner()

    @staticmethod
    def _validate_approval(proposal, approval):
        if approval.plan_fingerprint != proposal.fingerprint:
            raise ValueError("approval fingerprint mismatch")

    def execute(self, proposal, approval):
        task_id = proposal.plan.tasks[0].task_id
        self.calls.append((task_id, approval.approved_by))
        return CodingRunReport(
            plan_id=proposal.plan.plan_id,
            plan_fingerprint=proposal.fingerprint,
            status="succeeded",
            task_outcomes=(),
            patch_previews=(),
            applied_patches=(),
            validation_results=(),
            skipped_validation_profiles=(),
            changed_paths=(f"changed/{task_id}.py",),
        )


class _ValidationRunner:
    def __init__(self):
        self.calls = []

    def run(self, profile_name, *, proposal, approval):
        self.calls.append((profile_name, proposal.fingerprint, approval.approved_by))
        return SimpleNamespace(profile_name=profile_name, status="passed")


class _Reviewer:
    def __init__(self, *, invalid=False):
        self.invalid = invalid
        self.calls = []

    def execute(self, task, dependencies):
        self.calls.append((task.task_id, tuple(sorted(dependencies))))
        if self.invalid:
            return '{"decision":"recommend_acceptance"}'
        validation = json.loads(dependencies["validation_handoff"])
        assert validation["status"] == "succeeded"
        engineer_results = [
            json.loads(value)
            for key, value in dependencies.items()
            if key.startswith("engineer__")
        ]
        assert {item["task_id"] for item in engineer_results} == {"prepare", "verify"}
        return json.dumps({
            "proposal_fingerprint": validation["proposal_fingerprint"],
            "decision": "recommend_acceptance",
            "findings": ["Approved-scope implementation completed."],
            "residual_risks": [],
        })


def _proposal():
    return CodingPlanProposal(
        request=CodingTaskRequest("repo-1", "Implement a bounded feature"),
        plan=TaskPlan(
            "coding-plan-1",
            "Implement a bounded feature",
            (
                Task(
                    "prepare",
                    "Prepare feature",
                    "Add the core feature structure.",
                    acceptance_criteria=("Core structure exists.",),
                ),
                Task(
                    "verify",
                    "Verify feature",
                    "Add and run focused verification.",
                    dependencies=("prepare",),
                    acceptance_criteria=("Focused checks pass.",),
                ),
            ),
        ),
        write_scopes=(
            TaskWriteScope("prepare", ("src/feature.py",)),
            TaskWriteScope("verify", ("tests/test_feature.py",)),
        ),
        permitted_validation_profiles=("python-quality",),
    )


def _approval(proposal):
    return PlanApproval(
        plan_id=proposal.plan.plan_id,
        plan_version=proposal.plan.version,
        plan_fingerprint=proposal.fingerprint,
        approved_by="human-reviewer",
        approved_at=datetime.now(UTC),
        approved_write_scopes=proposal.write_scopes,
        approved_validation_profiles=proposal.permitted_validation_profiles,
    )


def test_submit_persists_three_role_handoffs_without_executing_code(tmp_path):
    proposal = _proposal()
    coding = _CodingOrchestrator()
    reviewer = _Reviewer()
    coordinator = EngineeringHandoffCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "handoff.sqlite"),
        coding,
        reviewer,
        owner_id="worker",
    )

    execution_id = coordinator.submit(proposal)
    status = coordinator.load_status(execution_id, proposal)

    assert status is not None
    assert status.status == "in_progress"
    assert status.ready == 1
    assert coding.calls == []
    assert reviewer.calls == []


def test_resume_requires_exact_human_approval_then_runs_planner_engineer_reviewer(tmp_path):
    proposal = _proposal()
    approval = _approval(proposal)
    coding = _CodingOrchestrator()
    reviewer = _Reviewer()
    coordinator = EngineeringHandoffCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "handoff.sqlite"),
        coding,
        reviewer,
        owner_id="worker",
    )
    execution_id = coordinator.submit(proposal)

    with pytest.raises(EngineeringHandoffError, match="explicit PlanApproval"):
        coordinator.resume(execution_id, proposal, None)
    assert coding.calls == []

    report = coordinator.resume(execution_id, proposal, approval)

    assert isinstance(report, MultiAgentReport)
    assert report.status == "succeeded", report.tasks[1].error
    assert report.tasks[1].error is None, report.tasks[1].error
    assert coding.calls == [
        ("prepare", "human-reviewer"),
        ("verify", "human-reviewer"),
    ]
    assert coding.validation_runner.calls == [
        ("python-quality", proposal.fingerprint, "human-reviewer"),
    ]
    assert reviewer.calls == [
        (
            "engineering_review",
            (
                "engineer__prepare",
                "engineer__verify",
                "plan_handoff",
                "validation_handoff",
            ),
        )
    ]
    planner = json.loads(report.tasks[0].result)
    assert planner["tasks"][1]["dependencies"] == ["prepare"]
    assert planner["tasks"][1]["assigned_role"] == "engineer"
    assert planner["write_scopes"][0]["paths"] == ["src/feature.py"]
    review = json.loads(report.tasks[-1].result)
    assert review["decision"] == "recommend_acceptance"
    assert review["proposal_fingerprint"] == proposal.fingerprint


def test_resume_rejects_approval_for_a_different_proposal(tmp_path):
    proposal = _proposal()
    changed = CodingPlanProposal(
        request=CodingTaskRequest("repo-1", "Different goal"),
        plan=TaskPlan(
            "coding-plan-2",
            "Different goal",
            (Task("one", "One", "Do one thing", acceptance_criteria=("Done.",)),),
        ),
        write_scopes=(),
        permitted_validation_profiles=(),
    )
    coding = _CodingOrchestrator()
    coordinator = EngineeringHandoffCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "handoff.sqlite"),
        coding,
        _Reviewer(),
        owner_id="worker",
    )
    execution_id = coordinator.submit(proposal)

    with pytest.raises(EngineeringHandoffError, match="exact coding proposal"):
        coordinator.resume(execution_id, proposal, _approval(changed))
    assert coding.calls == []


def test_invalid_reviewer_handoff_fails_closed_after_engineering_evidence(tmp_path):
    proposal = _proposal()
    coding = _CodingOrchestrator()
    reviewer = _Reviewer(invalid=True)
    coordinator = EngineeringHandoffCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "handoff.sqlite"),
        coding,
        reviewer,
        owner_id="worker",
    )
    execution_id = coordinator.submit(proposal)

    report = coordinator.resume(execution_id, proposal, _approval(proposal))

    assert report.status == "failed"
    assert report.tasks[1].error is None, report.tasks[1].error
    assert report.tasks[1].status.value == "completed"
    assert report.tasks[2].status.value == "completed"
    assert report.tasks[-1].status.value == "failed"
    assert coding.calls == [
        ("prepare", "human-reviewer"),
        ("verify", "human-reviewer"),
    ]


def test_restart_with_same_proposal_policy_and_approval_reuses_completed_handoffs(tmp_path):
    proposal = _proposal()
    approval = _approval(proposal)
    database = tmp_path / "handoff.sqlite"
    first_coding = _CodingOrchestrator()
    first = EngineeringHandoffCoordinator(
        SQLiteTaskExecutionStore(database),
        first_coding,
        _Reviewer(),
        owner_id="first-worker",
    )
    execution_id = first.submit(proposal)
    first_report = first.resume(execution_id, proposal, approval)
    assert first_report.status == "succeeded"
    assert len(first_coding.calls) == 2

    restarted_coding = _CodingOrchestrator()
    restarted = EngineeringHandoffCoordinator(
        SQLiteTaskExecutionStore(database),
        restarted_coding,
        _Reviewer(),
        owner_id="replacement-worker",
    )
    resumed = restarted.resume(execution_id, proposal, approval)

    assert resumed == first_report
    assert restarted_coding.calls == []


def test_changed_host_policy_version_cannot_resume_an_existing_handoff(
    tmp_path, monkeypatch,
):
    proposal = _proposal()
    approval = _approval(proposal)
    database = tmp_path / "handoff.sqlite"
    coding = _CodingOrchestrator()
    original = EngineeringHandoffCoordinator(
        SQLiteTaskExecutionStore(database),
        coding,
        _Reviewer(),
        owner_id="worker",
    )
    original_id = original.submit(proposal)

    monkeypatch.setattr(
        handoff_module, "_ENGINEERING_HANDOFF_POLICY_VERSION", 3,
    )
    changed_policy = EngineeringHandoffCoordinator(
        SQLiteTaskExecutionStore(database),
        coding,
        _Reviewer(),
        owner_id="worker",
    )
    replacement_id = changed_policy.submit(proposal)

    assert replacement_id != original_id
    with pytest.raises(EngineeringHandoffError, match="execution ID"):
        changed_policy.resume(original_id, proposal, approval)
    assert coding.calls == []


def test_approved_write_scopes_and_validation_profiles_are_bound_to_execution_id(tmp_path):
    proposal = _proposal()
    approval = _approval(proposal)
    coding = _CodingOrchestrator()
    coordinator = EngineeringHandoffCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "handoff.sqlite"),
        coding,
        _Reviewer(),
        owner_id="worker",
    )
    provisional_id = coordinator.submit(proposal)
    report = coordinator.resume(provisional_id, proposal, approval)

    narrowed = PlanApproval(
        plan_id=approval.plan_id,
        plan_version=approval.plan_version,
        plan_fingerprint=approval.plan_fingerprint,
        approved_by=approval.approved_by,
        approved_at=approval.approved_at,
        approved_write_scopes=(approval.approved_write_scopes[0],),
        approved_validation_profiles=(),
    )
    with pytest.raises(EngineeringHandoffError, match="approval and host policy"):
        coordinator.resume(report.execution_id, proposal, narrowed)

    assert len(coding.calls) == 2
    assert len(coding.validation_runner.calls) == 1
