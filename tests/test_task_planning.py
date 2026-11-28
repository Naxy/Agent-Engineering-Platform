from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from agent_engineering.models import Message, ToolCall
from agent_engineering.task_planning import (
    InMemoryTaskPlanStore,
    ProviderTaskPlanner,
    SQLiteTaskPlanStore,
    Task,
    TaskPlan,
    TaskPlanConflict,
    TaskPlanningError,
    TaskStatus,
)


def make_plan() -> TaskPlan:
    return TaskPlan(
        plan_id="plan-1",
        goal="Build a small service",
        tasks=(
            Task("design", "Design API", "Define endpoints", acceptance_criteria=("API spec",)),
            Task("implement", "Implement API", "Build endpoints", dependencies=("design",)),
            Task("test", "Test API", "Add tests", dependencies=("implement",)),
            Task("docs", "Document API", "Write usage docs", dependencies=("design",)),
        ),
    )


def test_task_plan_exposes_ready_tasks_in_declared_order() -> None:
    plan = make_plan()
    assert [task.task_id for task in plan.ready_tasks] == ["design"]
    assert plan.blocked_tasks == ()
    assert not plan.is_completed


def test_task_plan_transitions_and_releases_dependent_tasks() -> None:
    plan = make_plan().start_task("design")
    assert plan.ready_tasks == ()
    plan = plan.complete_task("design", "API contract approved")
    assert [task.task_id for task in plan.ready_tasks] == ["implement", "docs"]

    plan = plan.start_task("implement").complete_task("implement", "API implemented")
    assert [task.task_id for task in plan.ready_tasks] == ["test", "docs"]

    plan = plan.start_task("test").complete_task("test", "All tests pass")
    plan = plan.start_task("docs").complete_task("docs", "Docs published")
    assert plan.is_completed is True


def test_task_plan_rejects_start_before_dependencies_and_invalid_transitions() -> None:
    plan = make_plan()
    with pytest.raises(ValueError, match="not ready"):
        plan.start_task("implement")
    with pytest.raises(ValueError, match="not running"):
        plan.complete_task("design", "done")
    with pytest.raises(KeyError, match="unknown task"):
        plan.start_task("missing")


def test_failed_task_marks_downstream_tasks_as_blocked() -> None:
    plan = make_plan().start_task("design").fail_task("design", "design rejected")
    assert [task.task_id for task in plan.blocked_tasks] == [
        "implement",
        "test",
        "docs",
    ]
    assert plan.ready_tasks == ()
    assert plan.is_failed is True


@pytest.mark.parametrize(
    "tasks,match",
    [
        ((Task("a", "A", "A"), Task("a", "B", "B")), "unique"),
        ((Task("a", "A", "A", dependencies=("missing",)),), "unknown"),
        ((Task("a", "A", "A", dependencies=("a",)),), "itself"),
        (
            (
                Task("a", "A", "A", dependencies=("b",)),
                Task("b", "B", "B", dependencies=("a",)),
            ),
            "cycle",
        ),
    ],
)
def test_task_plan_rejects_invalid_dependency_graphs(tasks, match) -> None:
    with pytest.raises(ValueError, match=match):
        TaskPlan(plan_id="invalid", goal="Invalid", tasks=tasks)


def test_task_plan_rejects_completed_task_with_incomplete_dependency() -> None:
    with pytest.raises(ValueError, match="before its dependencies"):
        TaskPlan(
            plan_id="invalid-state",
            goal="Invalid",
            tasks=(
                Task("a", "A", "A"),
                Task("b", "B", "B", dependencies=("a",), status=TaskStatus.RUNNING),
            ),
        )


def test_task_plan_round_trip_preserves_state() -> None:
    plan = make_plan().start_task("design").complete_task("design", "approved")
    restored = TaskPlan.from_dict(plan.to_dict())
    assert restored == plan


class FakeProvider:
    def __init__(self, content: str) -> None:
        self.content = content
        self.seen: tuple[Message, ...] = ()
        self.tools = None

    def complete(self, messages: Sequence[Message], tools=()) -> Message:
        self.seen = tuple(messages)
        self.tools = tuple(tools)
        return Message(role="assistant", content=self.content)


def test_provider_task_planner_creates_dependency_aware_plan() -> None:
    provider = FakeProvider(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "design",
                        "title": "Design API",
                        "description": "Define endpoints",
                        "dependencies": [],
                        "acceptance_criteria": ["API contract"],
                    },
                    {
                        "id": "implement",
                        "title": "Implement API",
                        "description": "Build endpoints",
                        "dependencies": ["design"],
                        "acceptance_criteria": ["Endpoints work"],
                    },
                ]
            }
        )
    )
    plan = ProviderTaskPlanner(provider).create_plan("Build an API")

    assert plan.goal == "Build an API"
    assert [task.task_id for task in plan.ready_tasks] == ["design"]
    assert provider.tools == ()
    assert len(provider.seen) == 2
    assert "untrusted" in (provider.seen[0].content or "")
    assert "Build an API" in (provider.seen[1].content or "")


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not json",
        '{"tasks": []}',
        '{"tasks": [{"id":"a","title":"A","description":"A","status":"completed"}]}',
        '{"tasks": [{"id":"a","title":"A","description":"A","dependencies":["missing"]}]}',
        '{"tasks": [{"id":"a","title":"A","description":"A","dependencies":["b"]},'
        '{"id":"b","title":"B","description":"B","dependencies":["a"]}]}',
    ],
)
def test_provider_task_planner_rejects_invalid_plan_payloads(content: str) -> None:
    with pytest.raises(TaskPlanningError):
        ProviderTaskPlanner(FakeProvider(content)).create_plan("Build an API")


def test_provider_task_planner_rejects_tool_calls_and_provider_errors() -> None:
    class ToolCallingProvider:
        def complete(self, messages, tools=()):
            return Message(
                role="assistant",
                content="{}",
                tool_calls=(ToolCall(id="call-1", name="execute", arguments={}),),
            )

    with pytest.raises(TaskPlanningError, match="must not request tool calls"):
        ProviderTaskPlanner(ToolCallingProvider()).create_plan("Build an API")

    class BrokenProvider:
        def complete(self, messages, tools=()):
            raise TimeoutError("planner timed out")

    with pytest.raises(TimeoutError, match="timed out"):
        ProviderTaskPlanner(BrokenProvider()).create_plan("Build an API")


def test_in_memory_task_plan_store_uses_optimistic_versions() -> None:
    store = InMemoryTaskPlanStore()
    saved = store.save(make_plan())
    assert saved.version == 1
    changed = saved.start_task("design")
    updated = store.save(changed, expected_version=saved.version)
    assert updated.version == 2
    assert store.load("plan-1") == updated
    with pytest.raises(TaskPlanConflict, match="stale"):
        store.save(changed, expected_version=saved.version)


def test_sqlite_task_plan_store_survives_recreation_and_rejects_stale_write(
    tmp_path,
) -> None:
    database = tmp_path / "plans.db"
    first = SQLiteTaskPlanStore(database)
    saved = first.save(make_plan())
    changed = saved.start_task("design")
    updated = first.save(changed, expected_version=saved.version)

    second = SQLiteTaskPlanStore(database)
    assert second.load("plan-1") == updated
    with pytest.raises(TaskPlanConflict, match="stale"):
        second.save(changed, expected_version=saved.version)


def test_task_plan_rejects_blank_result_and_error() -> None:
    plan = make_plan().start_task("design")
    with pytest.raises(ValueError, match="non-empty"):
        plan.complete_task("design", " ")
    with pytest.raises(ValueError, match="non-empty"):
        plan.fail_task("design", "")
