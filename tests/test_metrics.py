from __future__ import annotations

import math

import pytest

from agent_engineering.metrics import (
    InMemoryMetricsRecorder,
    MetricKind,
    MetricPoint,
    record_metric,
)


def test_metric_point_validates_values_and_low_cardinality_labels() -> None:
    with pytest.raises(ValueError, match="finite"):
        MetricPoint.create("agent.events", math.nan)
    with pytest.raises(ValueError, match="unsupported metric label"):
        MetricPoint.create("agent.events", 1, labels={"run_id": "high-cardinality"})
    with pytest.raises(ValueError, match="non-negative"):
        MetricPoint.create("agent.events", -1)


def test_in_memory_recorder_is_thread_safe_and_snapshot_is_immutable() -> None:
    recorder = InMemoryMetricsRecorder()
    assert record_metric(recorder, "agent.events", 1, labels={"event_type": "run.started"})
    assert record_metric(
        recorder,
        "agent.duration_ms",
        12.5,
        kind=MetricKind.OBSERVATION,
    )
    snapshot = recorder.snapshot()
    assert len(snapshot) == 2
    assert snapshot[0].name == "agent.events"
    assert snapshot[1].kind == MetricKind.OBSERVATION
    recorder.clear()
    assert len(snapshot) == 2
    assert recorder.snapshot() == ()


def test_record_metric_fails_open_when_backend_raises() -> None:
    class BrokenRecorder:
        def record(self, point: MetricPoint) -> None:
            raise RuntimeError("backend unavailable")

    assert not record_metric(BrokenRecorder(), "agent.events", 1)
    assert not record_metric(None, "agent.events", 1)


def test_agent_emits_event_and_duration_metrics() -> None:
    from agent_engineering.agent import Agent
    from agent_engineering.models import Message
    from agent_engineering.tools import ToolRegistry

    class Provider:
        def complete(self, messages, tools=()):
            return Message(role="assistant", content="done")

    recorder = InMemoryMetricsRecorder()
    result = Agent(
        provider=Provider(),
        tools=ToolRegistry(),
        metrics_recorder=recorder,
    ).run_with_result("hello")
    points = recorder.snapshot()
    assert any(
        p.name == "agent.events" and dict(p.labels).get("event_type") == "run.started"
        for p in points
    )
    assert any(
        p.name == "agent.events" and dict(p.labels).get("event_type") == "run.completed"
        for p in points
    )
    assert result.run_id


def test_task_execution_emits_execution_and_duration_metrics() -> None:
    from agent_engineering.task_execution import InMemoryTaskLeaseStore, TaskExecutionEngine
    from agent_engineering.task_planning import InMemoryTaskPlanStore, Task, TaskPlan

    class Executor:
        def execute(self, task, context):
            return "done"

    plans = InMemoryTaskPlanStore()
    plans.save(
        TaskPlan(
            plan_id="plan-metrics",
            goal="test",
            tasks=(Task("task-1", "Task", "Do it"),),
        )
    )
    recorder = InMemoryMetricsRecorder()
    engine = TaskExecutionEngine(
        plans,
        InMemoryTaskLeaseStore(),
        Executor(),
        metrics_recorder=recorder,
    )
    claim = engine.claim_next("plan-metrics", "worker-metrics", now=100)
    assert claim is not None
    engine.execute_claim(claim, now=101)
    points = recorder.snapshot()
    assert any(p.name == "task.executions" and dict(p.labels).get("status") == "ok" for p in points)
    assert any(p.name == "task.execution.duration_ms" for p in points)


def test_worker_resume_emits_resume_metrics() -> None:
    from agent_engineering.worker import AgentWorker, InMemoryWorkerLeaseStore

    class Resumable:
        def resume(self, run_id, *, run_guard=None):
            if run_guard is not None:
                run_guard()
            return "done"

    recorder = InMemoryMetricsRecorder()
    AgentWorker(
        Resumable(),
        InMemoryWorkerLeaseStore(),
        owner_id="worker-metrics",
        metrics_recorder=recorder,
    ).resume("run-metrics")
    points = recorder.snapshot()
    assert any(p.name == "worker.resumes" and dict(p.labels).get("status") == "ok" for p in points)
    assert any(p.name == "worker.resume.duration_ms" for p in points)



def test_queue_summary_records_low_cardinality_observations(tmp_path) -> None:
    from agent_engineering.queue import SQLiteRunQueue
    from agent_engineering.queue_metrics import record_queue_summary

    queue = SQLiteRunQueue(tmp_path / "queue-metrics.db")
    queue.submit("private-run-id", "private payload", now=10)
    recorder = InMemoryMetricsRecorder()

    summary = record_queue_summary(queue, recorder, now=15)

    assert summary.pending == 1
    points = recorder.snapshot()
    assert any(
        point.name == "queue.tasks"
        and point.value == 1
        and dict(point.labels) == {"status": "pending"}
        for point in points
    )
    assert any(
        point.name == "queue.oldest_pending_age_seconds"
        and point.value == 5
        for point in points
    )
    assert all(
        "private-run-id" not in repr(point)
        and "private payload" not in repr(point)
        for point in points
    )
