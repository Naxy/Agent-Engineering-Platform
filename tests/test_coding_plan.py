from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timezone

import pytest

from agent_engineering.coding_plan import (
    ApprovalConflict,
    CodingPlanError,
    CodingPlanPlanner,
    CodingPlanPolicy,
    CodingTaskRequest,
    InMemoryPlanApprovalStore,
    PlanApprovalService,
    TaskWriteScope,
)
from agent_engineering.models import Message
from agent_engineering.task_planning import TaskPlanningError


class FakeProvider:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.messages = ()
        self.tools = None

    def complete(self, messages: Sequence[Message], tools=()) -> Message:
        self.messages = tuple(messages)
        self.tools = tuple(tools)
        return Message(role="assistant", content=json.dumps(self.payload))


def valid_payload():
    return {
        "tasks": [
            {
                "id": "inspect", "title": "Inspect existing API",
                "description": "Read relevant source and tests", "dependencies": [],
                "acceptance_criteria": ["Relevant API behavior is documented"], "write_paths": [],
            },
            {
                "id": "implement", "title": "Implement requested change",
                "description": "Update API implementation", "dependencies": ["inspect"],
                "acceptance_criteria": ["New behavior is covered by tests"],
                "write_paths": ["src/api.py", "tests/test_api.py"],
            },
        ]
    }


def make_proposal(*, payload=None, policy=None):
    provider = FakeProvider(payload or valid_payload())
    policy = policy or CodingPlanPolicy(
        allowed_write_paths=("src", "tests"), validation_profiles=("pytest", "ruff")
    )
    request = CodingTaskRequest(
        repository_id="repo-123", goal="Add a safe API endpoint",
        repository_context="The project uses FastAPI.",
    )
    proposal = CodingPlanPlanner(provider, policy).create_proposal(request)
    return provider, proposal


def test_planner_reuses_task_plan_and_host_configured_profiles():
    provider, proposal = make_proposal()
    assert [task.task_id for task in proposal.plan.tasks] == ["inspect", "implement"]
    assert proposal.plan.tasks[1].dependencies == ("inspect",)
    assert proposal.permitted_validation_profiles == ("pytest", "ruff")
    assert provider.tools == ()
    assert "goal_untrusted_data" in provider.messages[1].content


def test_planner_rejects_path_traversal_absolute_windows_and_secret_paths():
    for path in ("../outside.py", "/etc/passwd", "C:\\secrets.txt", ".env", "src/id_rsa"):
        payload = valid_payload()
        payload["tasks"][1]["write_paths"] = [path]
        with pytest.raises(TaskPlanningError):
            make_proposal(payload=payload)


def test_planner_rejects_paths_outside_host_scope():
    payload = valid_payload()
    payload["tasks"][1]["write_paths"] = ["docs/guide.md"]
    with pytest.raises(TaskPlanningError, match="outside"):
        make_proposal(payload=payload)


def test_planner_rejects_empty_write_allowlist_for_any_proposed_write():
    with pytest.raises(TaskPlanningError, match="outside"):
        make_proposal(policy=CodingPlanPolicy())


def test_planner_rejects_invalid_task_ids():
    payload = valid_payload()
    payload["tasks"][0]["id"] = "inspect;run-shell"
    with pytest.raises(TaskPlanningError, match="task IDs"):
        make_proposal(payload=payload)


def test_planner_rejects_duplicate_paths_and_unknown_fields():
    payload = valid_payload()
    payload["tasks"][1]["write_paths"] = ["src/api.py", "src/api.py"]
    with pytest.raises(TaskPlanningError):
        make_proposal(payload=payload)
    payload = valid_payload()
    payload["tasks"][1]["run_shell"] = "rm -rf ."
    with pytest.raises(TaskPlanningError):
        make_proposal(payload=payload)


def test_planner_enforces_task_count_depth_goal_and_context_limits():
    with pytest.raises(TaskPlanningError, match="max_tasks"):
        make_proposal(policy=CodingPlanPolicy(
            max_tasks=1, allowed_write_paths=("src", "tests")
        ))
    with pytest.raises(TaskPlanningError, match="max_plan_depth"):
        make_proposal(policy=CodingPlanPolicy(
            max_plan_depth=1, allowed_write_paths=("src", "tests")
        ))
    planner = CodingPlanPlanner(
        FakeProvider(valid_payload()),
        CodingPlanPolicy(max_context_chars=3, allowed_write_paths=("src",)),
    )
    with pytest.raises(CodingPlanError, match="context"):
        planner.create_proposal(CodingTaskRequest("repo", "goal", "too long"))
    goal_limited = CodingPlanPlanner(
        FakeProvider(valid_payload()),
        CodingPlanPolicy(max_goal_chars=3, allowed_write_paths=("src", "tests")),
    )
    with pytest.raises(CodingPlanError, match="goal"):
        goal_limited.create_proposal(CodingTaskRequest("repo", "goal is too long"))


def test_planner_requires_bounded_acceptance_criteria():
    payload = valid_payload()
    payload["tasks"][0]["acceptance_criteria"] = []
    with pytest.raises(TaskPlanningError, match="acceptance criteria"):
        make_proposal(payload=payload)
    payload = valid_payload()
    payload["tasks"][0]["acceptance_criteria"] = ["criterion"] * 9
    with pytest.raises(TaskPlanningError, match="max_acceptance_criteria"):
        make_proposal(payload=payload)


def test_planner_rejects_invalid_dependency_graph():
    payload = valid_payload()
    payload["tasks"][0]["dependencies"] = ["implement"]
    with pytest.raises(TaskPlanningError, match="cycle"):
        make_proposal(payload=payload)


def test_planner_rejects_invalid_top_level_shape():
    with pytest.raises(TaskPlanningError, match="top-level"):
        make_proposal(payload={"tasks": valid_payload()["tasks"], "approved": True})


def test_approval_is_explicit_and_can_only_narrow_paths_and_profiles():
    _, proposal = make_proposal()
    store = InMemoryPlanApprovalStore()
    timestamp = datetime(2026, 12, 2, tzinfo=timezone.utc)
    service = PlanApprovalService(store, clock=lambda: timestamp)
    approval = service.approve(
        proposal, approved_by="project-owner",
        approved_write_scopes=(TaskWriteScope("implement", ("src/api.py",)),),
        approved_validation_profiles=("pytest",),
    )
    assert approval.approved_by == "project-owner"
    assert approval.approved_at == timestamp
    assert approval.approved_write_scopes == (TaskWriteScope("implement", ("src/api.py",)),)
    assert approval.approved_validation_profiles == ("pytest",)
    assert approval.plan_fingerprint == proposal.fingerprint
    assert store.load(proposal.plan.plan_id) == approval


def test_approval_cannot_expand_write_scope_or_validation_permissions():
    _, proposal = make_proposal()
    service = PlanApprovalService(InMemoryPlanApprovalStore())
    with pytest.raises(ValueError, match="subset"):
        service.approve(
            proposal, approved_by="owner",
            approved_write_scopes=(TaskWriteScope("implement", ("src/new.py",)),),
        )
    with pytest.raises(ValueError, match="host policy"):
        service.approve(
            proposal, approved_by="owner", approved_validation_profiles=("deploy",)
        )


def test_approval_requires_human_actor_and_is_single_assignment():
    _, proposal = make_proposal()
    store = InMemoryPlanApprovalStore()
    service = PlanApprovalService(store)
    with pytest.raises(ValueError, match="approved_by"):
        service.approve(proposal, approved_by=" ")
    service.approve(proposal, approved_by="owner")
    with pytest.raises(ApprovalConflict):
        service.approve(proposal, approved_by="owner-again")


def test_approval_rejects_unknown_or_duplicate_task_scopes():
    _, proposal = make_proposal()
    service = PlanApprovalService(InMemoryPlanApprovalStore())
    with pytest.raises(ValueError, match="subset"):
        service.approve(
            proposal, approved_by="owner",
            approved_write_scopes=(TaskWriteScope("missing", ("src/api.py",)),),
        )
    with pytest.raises(ValueError, match="unique"):
        service.approve(
            proposal, approved_by="owner",
            approved_write_scopes=(
                TaskWriteScope("implement", ("src/api.py",)),
                TaskWriteScope("implement", ("tests/test_api.py",)),
            ),
        )
