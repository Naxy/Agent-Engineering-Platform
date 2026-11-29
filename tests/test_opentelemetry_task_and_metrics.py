from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from agent_engineering.integrations.opentelemetry import (
    OpenTelemetryMetricsRecorder,
    OpenTelemetryTaskTraceRecorder,
)
from agent_engineering.metrics import MetricKind, MetricPoint
from agent_engineering.task_execution import (
    InMemoryTaskLeaseStore,
    TaskExecutionEngine,
    TaskExecutionEvent,
    TaskExecutionEventType,
)
from agent_engineering.task_planning import InMemoryTaskPlanStore, Task, TaskPlan


def make_task_event(event_type, **kwargs):
    return TaskExecutionEvent(
        event_type=event_type,
        plan_id="plan-123",
        task_id="task-456",
        worker_id="worker-1",
        fencing_token=7,
        **kwargs,
    )


def test_task_recorder_exports_native_independent_lifecycle_span():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    recorder = OpenTelemetryTaskTraceRecorder(provider)
    try:
        recorder(make_task_event(TaskExecutionEventType.EXECUTION_STARTED))
        recorder(
            make_task_event(
                TaskExecutionEventType.EXECUTION_FINISHED,
                status="ok",
                task_status="completed",
                duration_ms=18.25,
            )
        )

        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        span = spans[0]
        assert span.name == "task.execute"
        assert span.parent is None
        assert span.status.status_code == StatusCode.OK
        assert span.attributes["task.plan_id"] == "plan-123"
        assert span.attributes["task.id"] == "task-456"
        assert span.attributes["worker.id"] == "worker-1"
        assert span.attributes["task.fencing_token"] == 7
        assert span.attributes["duration_ms"] == 18.25
    finally:
        provider.shutdown()


def test_task_recorder_marks_failed_execution_as_error():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    recorder = OpenTelemetryTaskTraceRecorder(provider)
    try:
        recorder(make_task_event(TaskExecutionEventType.EXECUTION_STARTED))
        recorder(
            make_task_event(
                TaskExecutionEventType.EXECUTION_FINISHED,
                status="error",
                task_status="unknown",
                error_type="TaskLeaseLost",
            )
        )
        span = exporter.get_finished_spans()[0]
        assert span.status.status_code == StatusCode.ERROR
        assert span.attributes["error.type"] == "TaskLeaseLost"
    finally:
        provider.shutdown()


def test_metrics_recorder_maps_counter_and_observation_to_sdk_instruments():
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    recorder = OpenTelemetryMetricsRecorder(provider)
    try:
        recorder.record(
            MetricPoint.create(
                "task.executions",
                1,
                labels={"status": "ok", "task_status": "completed"},
            )
        )
        recorder.record(
            MetricPoint.create(
                "task.execution.duration_ms",
                18.25,
                kind=MetricKind.OBSERVATION,
            )
        )

        data = reader.get_metrics_data()
        metrics = {
            metric.name: metric
            for resource in data.resource_metrics
            for scope in resource.scope_metrics
            for metric in scope.metrics
        }
        counter_point = metrics["task.executions"].data.data_points[0]
        histogram_point = metrics["task.execution.duration_ms"].data.data_points[0]
        assert counter_point.value == 1
        assert counter_point.attributes == {
            "status": "ok",
            "task_status": "completed",
        }
        assert histogram_point.count == 1
        assert histogram_point.sum == 18.25
    finally:
        provider.shutdown()


def test_task_engine_emits_lifecycle_events_without_changing_execution():
    plan_store = InMemoryTaskPlanStore()
    plan_store.save(
        TaskPlan(
            plan_id="plan-events",
            goal="Run one task",
            tasks=(Task("task", "Task", "Execute task"),),
        )
    )
    events = []

    class Executor:
        def execute(self, task, context):
            return "done"

    engine = TaskExecutionEngine(
        plan_store,
        InMemoryTaskLeaseStore(),
        Executor(),
        automatic_heartbeat=False,
        event_handler=events.append,
    )
    claim = engine.claim_next("plan-events", "worker-1", now=100)
    assert claim is not None
    result = engine.execute_claim(claim, now=101)

    assert result.succeeded
    assert [event.event_type for event in events] == [
        TaskExecutionEventType.EXECUTION_STARTED,
        TaskExecutionEventType.EXECUTION_FINISHED,
    ]
    assert events[1].status == "ok"
    assert events[1].task_status == "completed"
    assert events[1].duration_ms is not None


def test_task_engine_isolates_lifecycle_handler_failures():
    plan_store = InMemoryTaskPlanStore()
    plan_store.save(
        TaskPlan(
            plan_id="plan-observer-failure",
            goal="Run one task",
            tasks=(Task("task", "Task", "Execute task"),),
        )
    )

    class Executor:
        def execute(self, task, context):
            return "done"

    def failing_handler(event):
        raise RuntimeError("telemetry unavailable")

    engine = TaskExecutionEngine(
        plan_store,
        InMemoryTaskLeaseStore(),
        Executor(),
        automatic_heartbeat=False,
        event_handler=failing_handler,
    )
    claim = engine.claim_next("plan-observer-failure", "worker-1", now=100)
    assert claim is not None
    result = engine.execute_claim(claim, now=101)
    assert result.succeeded
