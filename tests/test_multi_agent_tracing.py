from __future__ import annotations

from pathlib import Path

from agent_engineering import (
    InMemoryTraceStore,
    MultiAgentCoordinator,
    SpanKind,
    SpanStatus,
    SQLiteTaskExecutionStore,
    Task,
    TaskAssignment,
    TaskPlan,
)


class _Role:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def execute(self, task, dependencies):
        if self.fail:
            raise RuntimeError("private provider response must not be recorded")
        return f"completed {task.task_id}"


def _plan() -> TaskPlan:
    return TaskPlan(
        "trace-plan",
        "Trace task execution",
        (
            Task("research", "Research", "Collect evidence"),
            Task(
                "review",
                "Review",
                "Review committed evidence",
                dependencies=("research",),
            ),
        ),
    )


def _assignments() -> tuple[TaskAssignment, ...]:
    return (
        TaskAssignment("research", "researcher"),
        TaskAssignment("review", "reviewer"),
    )


def test_multi_agent_records_successful_task_spans_with_execution_correlation(
    tmp_path: Path,
) -> None:
    traces = InMemoryTraceStore()
    coordinator = MultiAgentCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "tasks.sqlite"),
        {"researcher": _Role(), "reviewer": _Role()},
        owner_id="worker",
        trace_store=traces,
    )

    report = coordinator.run(_plan(), _assignments())
    spans = traces.get_trace(report.execution_id)
    task_spans = [span for span in spans if span.name == "multi_agent.task.execute"]

    assert report.status == "succeeded"
    assert len(task_spans) == 2
    assert all(span.kind is SpanKind.TASK for span in task_spans)
    assert all(span.status is SpanStatus.OK for span in task_spans)
    assert {dict(span.attributes)["task_id"] for span in task_spans} == {
        "research",
        "review",
    }
    assert all(
        dict(span.attributes)["execution_id"] == report.execution_id
        for span in task_spans
    )
    assert all(span.duration_ms is not None for span in task_spans)


def test_multi_agent_records_bounded_failure_diagnostics(tmp_path: Path) -> None:
    traces = InMemoryTraceStore()
    coordinator = MultiAgentCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "tasks.sqlite"),
        {"researcher": _Role(fail=True), "reviewer": _Role()},
        owner_id="worker",
        max_parallel_tasks=1,
        trace_store=traces,
    )

    report = coordinator.run(_plan(), _assignments())
    spans = traces.get_trace(report.execution_id)
    task_spans = [span for span in spans if span.name == "multi_agent.task.execute"]

    assert report.status == "failed"
    assert len(task_spans) == 1
    span = task_spans[0]
    attributes = dict(span.attributes)
    assert span.status is SpanStatus.ERROR
    assert attributes["task_id"] == "research"
    assert attributes["error_type"] == "RuntimeError"
    assert "private" not in str(attributes)
    assert "provider response" not in str(attributes)


def test_trace_store_failure_never_changes_multi_agent_task_outcome(tmp_path: Path) -> None:
    class BrokenTraceStore:
        def append(self, span) -> None:
            raise OSError("trace database unavailable")

        def get_trace(self, trace_id):
            return ()

        def delete_trace(self, trace_id):
            return 0

        def delete_before(self, cutoff):
            return 0

    coordinator = MultiAgentCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "tasks.sqlite"),
        {"researcher": _Role(), "reviewer": _Role()},
        owner_id="worker",
        trace_store=BrokenTraceStore(),
    )

    report = coordinator.run(_plan(), _assignments())

    assert report.status == "succeeded"



def test_multi_agent_parent_span_correlates_child_task_spans(tmp_path: Path) -> None:
    traces = InMemoryTraceStore()
    coordinator = MultiAgentCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "tasks.sqlite"),
        {"researcher": _Role(), "reviewer": _Role()},
        owner_id="worker",
        trace_store=traces,
    )

    report = coordinator.run(_plan(), _assignments())
    spans = traces.get_trace(report.execution_id)
    parents = [span for span in spans if span.name == "multi_agent.execution.resume"]
    children = [span for span in spans if span.name == "multi_agent.task.execute"]

    assert report.status == "succeeded"
    assert len(parents) == 1
    assert parents[0].kind is SpanKind.AGENT
    assert parents[0].status is SpanStatus.OK
    assert parents[0].parent_span_id is None
    assert len(children) == 2
    assert all(span.parent_span_id == parents[0].span_id for span in children)
    assert all(span.trace_id == parents[0].trace_id for span in children)


def test_multi_agent_parent_span_reports_failed_execution(tmp_path: Path) -> None:
    traces = InMemoryTraceStore()
    coordinator = MultiAgentCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "tasks.sqlite"),
        {"researcher": _Role(fail=True), "reviewer": _Role()},
        owner_id="worker",
        max_parallel_tasks=1,
        trace_store=traces,
    )

    report = coordinator.run(_plan(), _assignments())
    spans = traces.get_trace(report.execution_id)
    parent = next(span for span in spans if span.name == "multi_agent.execution.resume")

    assert report.status == "failed"
    assert parent.status is SpanStatus.ERROR
    assert dict(parent.attributes)["execution_status"] == "error"



def test_multi_agent_records_scheduler_dispatch_and_wait_spans(tmp_path: Path) -> None:
    traces = InMemoryTraceStore()
    coordinator = MultiAgentCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "tasks.sqlite"),
        {"researcher": _Role(), "reviewer": _Role()},
        owner_id="worker",
        max_parallel_tasks=1,
        trace_store=traces,
    )

    report = coordinator.run(_plan(), _assignments())
    spans = traces.get_trace(report.execution_id)
    parent = next(
        span for span in spans if span.name == "multi_agent.execution.resume"
    )
    dispatch = [
        span for span in spans if span.name == "multi_agent.scheduler.dispatch"
    ]
    waits = [span for span in spans if span.name == "multi_agent.scheduler.wait"]

    assert report.status == "succeeded"
    assert dispatch
    assert waits
    assert all(span.kind is SpanKind.INTERNAL for span in dispatch + waits)
    assert all(span.parent_span_id == parent.span_id for span in dispatch + waits)
    assert all(span.duration_ms is not None for span in dispatch + waits)
    assert all(
        dict(span.attributes)["max_parallel_tasks"] == 1
        for span in dispatch + waits
    )
    assert all(
        "task_description" not in dict(span.attributes)
        and "result" not in dict(span.attributes)
        for span in dispatch + waits
    )
