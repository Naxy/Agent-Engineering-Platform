from __future__ import annotations

import json

import pytest

from agent_engineering.model_pricing import ModelPrice
from agent_engineering.models import Message
from agent_engineering.multi_agent import (
    ModelRoleAgent,
    MultiAgentCoordinator,
    RetryableRoleError,
    RoleConflictPolicy,
    RoleRetryPolicy,
    TaskAssignment,
    _RoleExecutor,
)
from agent_engineering.task_execution import TaskExecutionContext, TaskLeaseLost
from agent_engineering.task_execution_store import SQLiteTaskExecutionStore
from agent_engineering.task_planning import Task, TaskPlan, TaskPlanConflict, TaskStatus
from agent_engineering.token_usage import TokenUsage
from agent_engineering.tracing import SQLiteTraceStore, TraceSpan


def _plan():
    return TaskPlan(
        "retry-plan",
        "Exercise bounded role attempts",
        (Task("task", "Run task", "Execute one bounded task"),),
    )


class _AlwaysTransient:
    def __init__(self):
        self.calls = 0

    def execute(self, task, dependencies):
        self.calls += 1
        raise RetryableRoleError("resource_busy")


def test_retryable_role_error_retries_only_within_persisted_budget(tmp_path):
    database = tmp_path / "retry.sqlite"
    store = SQLiteTaskExecutionStore(database)
    traces = SQLiteTraceStore(database)

    class OneTransientFailure:
        def __init__(self):
            self.calls = 0

        def execute(self, task, dependencies):
            self.calls += 1
            if self.calls == 1:
                raise RetryableRoleError("resource_busy")
            return "completed"

    agent = OneTransientFailure()
    policy = RoleRetryPolicy(
        max_attempts=2,
        retryable_categories=("resource_busy",),
        replay_safe=True,
    )
    coordinator = MultiAgentCoordinator(
        store,
        {"worker": agent},
        owner_id="worker-a",
        trace_store=traces,
        role_retry_policies={"worker": policy},
    )
    execution_id = coordinator.submit(_plan(), (TaskAssignment("task", "worker"),))
    _, registration = store.load_registered_plan(execution_id)
    persisted = json.loads(registration)
    assert persisted["retry_policies"]["worker"] == policy.to_dict()
    assert persisted["conflict_policy"] == RoleConflictPolicy().to_dict()

    report = coordinator.resume(execution_id)

    assert report.status == "succeeded"
    assert agent.calls == 2
    evidence = coordinator.load_role_evidence(execution_id, task_id="task")
    starts = [span for span in evidence if span.name.endswith(".attempt.start")]
    finishes = [span for span in evidence if span.name.endswith(".attempt.finish")]
    assert len(starts) == 2
    assert len(finishes) == 2
    assert [dict(span.attributes)["attempt"] for span in starts] == [1, 2]
    assert [dict(span.attributes)["outcome"] for span in finishes] == [
        "failed", "succeeded",
    ]
    assert all(dict(span.attributes)["fencing_token"] >= 1 for span in starts)


def test_retry_budget_exhaustion_is_finite_and_persisted(tmp_path):
    database = tmp_path / "exhausted.sqlite"
    store = SQLiteTaskExecutionStore(database)
    traces = SQLiteTraceStore(database)
    agent = _AlwaysTransient()
    coordinator = MultiAgentCoordinator(
        store,
        {"worker": agent},
        owner_id="worker-a",
        trace_store=traces,
        role_retry_policies={
            "worker": RoleRetryPolicy(
                max_attempts=2,
                retryable_categories=("resource_busy",),
                replay_safe=True,
            ),
        },
    )
    execution_id = coordinator.submit(_plan(), (TaskAssignment("task", "worker"),))

    report = coordinator.resume(execution_id)
    repeated = coordinator.resume(execution_id)

    assert report.status == "failed"
    assert repeated.status == "failed"
    assert report.tasks[0].status is TaskStatus.FAILED
    assert agent.calls == 2
    attempts = coordinator.load_role_evidence(execution_id, task_id="task")
    assert len([span for span in attempts if span.name.endswith(".attempt.start")]) == 2


def test_interrupted_non_replay_safe_attempt_is_fenced_without_reexecution(tmp_path):
    database = tmp_path / "interrupted.sqlite"
    store = SQLiteTaskExecutionStore(database)
    traces = SQLiteTraceStore(database)

    class SideEffectAgent:
        def __init__(self):
            self.calls = 0

        def execute(self, task, dependencies):
            self.calls += 1
            return "should not execute after interrupted side effect"

    agent = SideEffectAgent()
    coordinator = MultiAgentCoordinator(
        store,
        {"engineer": agent},
        owner_id="replacement-worker",
        trace_store=traces,
        role_retry_policies={
            "engineer": RoleRetryPolicy(max_attempts=1, replay_safe=False),
        },
    )
    execution_id = coordinator.submit(_plan(), (TaskAssignment("task", "engineer"),))
    traces.append(TraceSpan.create(
        trace_id=execution_id,
        name="multi_agent.role.attempt.start",
        attributes={
            "task_id": "task",
            "role": "engineer",
            "attempt": 1,
            "worker_id": "old-worker",
            "fencing_token": 7,
            "attempt_state": "started",
        },
    ))

    report = coordinator.resume(execution_id)

    assert report.status == "failed"
    assert agent.calls == 0
    conflicts = [
        span for span in coordinator.load_role_evidence(execution_id)
        if span.name == "multi_agent.role.conflict"
    ]
    assert len(conflicts) == 1
    assert dict(conflicts[0].attributes)["decision"] == "reject_stale_result"


def test_replay_safe_role_can_take_over_expired_lease_with_new_fencing_token(tmp_path):
    database = tmp_path / "takeover.sqlite"
    store = SQLiteTaskExecutionStore(database)
    traces = SQLiteTraceStore(database)

    class ReplaySafeAgent:
        def __init__(self):
            self.calls = 0

        def execute(self, task, dependencies):
            self.calls += 1
            return "recovered"

    agent = ReplaySafeAgent()
    coordinator = MultiAgentCoordinator(
        store,
        {"planner": agent},
        owner_id="replacement-worker",
        trace_store=traces,
        role_retry_policies={
            "planner": RoleRetryPolicy(max_attempts=2, replay_safe=True),
        },
    )
    execution_id = coordinator.submit(_plan(), (TaskAssignment("task", "planner"),))
    _, old_lease = store.claim_task(
        execution_id, "task", "old-worker", 1, now=0,
    )
    traces.append(TraceSpan.create(
        trace_id=execution_id,
        name="multi_agent.role.attempt.start",
        attributes={
            "task_id": "task",
            "role": "planner",
            "attempt": 1,
            "worker_id": "old-worker",
            "fencing_token": old_lease.fencing_token,
            "attempt_state": "started",
        },
    ))

    report = coordinator.resume(execution_id)

    assert report.status == "succeeded"
    assert agent.calls == 1
    starts = [
        dict(span.attributes)
        for span in coordinator.load_role_evidence(execution_id)
        if span.name.endswith(".attempt.start")
    ]
    assert [item["attempt"] for item in starts] == [1, 2]
    assert starts[1]["fencing_token"] > starts[0]["fencing_token"]


def test_model_role_attempt_records_token_cost_and_latency_evidence(tmp_path):
    database = tmp_path / "model-evidence.sqlite"
    store = SQLiteTaskExecutionStore(database)
    traces = SQLiteTraceStore(database)

    class Provider:
        model = "unit-test-model"

        def complete(self, messages, tools=()):
            return Message(
                role="assistant",
                content="completed",
                usage=TokenUsage(input_tokens=100, output_tokens=20, total_tokens=120),
            )

    coordinator = MultiAgentCoordinator(
        store,
        {
            "model": ModelRoleAgent(
                Provider(),
                "Return a concise result.",
                price=ModelPrice(input_usd="1", output_usd="2"),
            ),
        },
        owner_id="worker-a",
        trace_store=traces,
        role_retry_policies={"model": RoleRetryPolicy(max_attempts=1, replay_safe=True)},
    )
    execution_id = coordinator.submit(_plan(), (TaskAssignment("task", "model"),))
    report = coordinator.resume(execution_id)

    assert report.status == "succeeded"
    finish = next(
        span for span in coordinator.load_role_evidence(execution_id)
        if span.name.endswith(".attempt.finish")
    )
    attributes = dict(finish.attributes)
    assert attributes["provider"] == "Provider"
    assert attributes["model"] == "unit-test-model"
    assert attributes["prompt_units"] == 100
    assert attributes["completion_units"] == 20
    assert attributes["total_units"] == 120
    assert attributes["usage_status"] == "known"
    assert attributes["cost_usd"] == pytest.approx(0.00014)
    assert attributes["cost_estimated"] is False
    assert attributes["duration_ms"] >= 0


def test_retry_policy_change_cannot_resume_existing_execution(tmp_path):
    database = tmp_path / "policy-identity.sqlite"
    store = SQLiteTaskExecutionStore(database)
    traces = SQLiteTraceStore(database)
    agent = _AlwaysTransient()
    first = MultiAgentCoordinator(
        store,
        {"worker": agent},
        owner_id="worker-a",
        trace_store=traces,
        role_retry_policies={"worker": RoleRetryPolicy(max_attempts=2)},
    )
    execution_id = first.submit(_plan(), (TaskAssignment("task", "worker"),))
    changed = MultiAgentCoordinator(
        SQLiteTaskExecutionStore(database),
        {"worker": agent},
        owner_id="worker-b",
        trace_store=SQLiteTraceStore(database),
        role_retry_policies={"worker": RoleRetryPolicy(max_attempts=3)},
    )
    with pytest.raises(TaskPlanConflict, match="retry policies"):
        changed.resume(execution_id)


def test_role_failure_category_outside_policy_is_not_retried(tmp_path):
    database = tmp_path / "category.sqlite"
    store = SQLiteTaskExecutionStore(database)
    traces = SQLiteTraceStore(database)
    agent = _AlwaysTransient()
    coordinator = MultiAgentCoordinator(
        store,
        {"worker": agent},
        owner_id="worker-a",
        trace_store=traces,
        role_retry_policies={
            "worker": RoleRetryPolicy(
                max_attempts=4,
                retryable_categories=("provider_timeout",),
                replay_safe=True,
            ),
        },
    )
    execution_id = coordinator.submit(_plan(), (TaskAssignment("task", "worker"),))

    report = coordinator.resume(execution_id)

    assert report.status == "failed"
    assert agent.calls == 1
    evidence = coordinator.load_role_evidence(execution_id, task_id="task")
    assert len([span for span in evidence if span.name.endswith(".attempt.start")]) == 1


def test_stale_worker_result_is_rejected_and_side_effect_is_not_replayed(tmp_path):
    database = tmp_path / "stale-worker.sqlite"
    store = SQLiteTaskExecutionStore(database)
    traces = SQLiteTraceStore(database)

    class SideEffectAgent:
        def __init__(self):
            self.calls = 0

        def execute(self, task, dependencies):
            self.calls += 1
            return "stale result must not commit"

    agent = SideEffectAgent()
    policy = RoleRetryPolicy(max_attempts=2, replay_safe=False)
    coordinator = MultiAgentCoordinator(
        store,
        {"engineer": agent},
        owner_id="original-worker",
        trace_store=traces,
        role_retry_policies={"engineer": policy},
    )
    execution_id = coordinator.submit(_plan(), (TaskAssignment("task", "engineer"),))
    plan, _ = store.load_registered_plan(execution_id)
    executor = _RoleExecutor(
        store,
        {"engineer": agent},
        {"task": "engineer"},
        traces,
        retry_policies={"engineer": policy},
        worker_id="original-worker",
    )

    guard_calls = 0

    def lose_lease_after_role_execution():
        nonlocal guard_calls
        guard_calls += 1
        if guard_calls == 3:
            raise TaskLeaseLost("successor fencing token replaced this worker")

    stale_context = TaskExecutionContext(
        execution_id, "task", f"{execution_id}:task", 7,
        lose_lease_after_role_execution,
    )
    with pytest.raises(TaskLeaseLost):
        executor.execute(plan.tasks[0], stale_context)

    assert agent.calls == 1
    stored = store.load(execution_id)
    assert stored is not None
    assert stored.tasks[0].result is None

    replacement_context = TaskExecutionContext(
        execution_id, "task", f"{execution_id}:task", 8,
    )
    with pytest.raises(RuntimeError, match="host policy blocks replay"):
        executor.execute(plan.tasks[0], replacement_context)

    assert agent.calls == 1
    conflicts = [
        dict(span.attributes)
        for span in coordinator.load_role_evidence(execution_id)
        if span.name == "multi_agent.role.conflict"
    ]
    assert len(conflicts) == 2
    assert all(item["decision"] == "reject_stale_result" for item in conflicts)


def test_role_result_is_not_committed_when_finish_evidence_cannot_be_persisted(
    tmp_path, monkeypatch,
):
    database = tmp_path / "finish-evidence.sqlite"
    store = SQLiteTaskExecutionStore(database)
    traces = SQLiteTraceStore(database)

    class SuccessfulAgent:
        def __init__(self):
            self.calls = 0

        def execute(self, task, dependencies):
            self.calls += 1
            return "generated result"

    agent = SuccessfulAgent()
    original_append = traces.append

    def fail_finish_span(span):
        if span.name == "multi_agent.role.attempt.finish":
            raise OSError("simulated trace storage outage")
        original_append(span)

    monkeypatch.setattr(traces, "append", fail_finish_span)
    coordinator = MultiAgentCoordinator(
        store,
        {"worker": agent},
        owner_id="worker-a",
        trace_store=traces,
        role_retry_policies={
            "worker": RoleRetryPolicy(max_attempts=1, replay_safe=True),
        },
    )
    execution_id = coordinator.submit(_plan(), (TaskAssignment("task", "worker"),))

    report = coordinator.resume(execution_id)

    assert report.status == "failed"
    assert report.tasks[0].result is None
    assert agent.calls == 1
    evidence = coordinator.load_role_evidence(execution_id, task_id="task")
    assert len([span for span in evidence if span.name.endswith(".attempt.start")]) == 1
    assert not [span for span in evidence if span.name.endswith(".attempt.finish")]
