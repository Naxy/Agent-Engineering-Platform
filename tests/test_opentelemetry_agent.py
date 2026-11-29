from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from agent_engineering.integrations.opentelemetry import OpenTelemetryAgentTraceRecorder
from agent_engineering.runtime import AgentEvent, AgentEventType


def make_event(event_type, **kwargs):
    return AgentEvent.create(run_id="run-123", event_type=event_type, **kwargs)


def make_recorder():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return OpenTelemetryAgentTraceRecorder(provider), exporter, provider


def test_agent_recorder_exports_native_parented_lifecycle_spans():
    recorder, exporter, provider = make_recorder()
    try:
        recorder(make_event(AgentEventType.RUN_STARTED))
        recorder(make_event(AgentEventType.MODEL_REQUEST_STARTED, turn=1))
        recorder(
            make_event(
                AgentEventType.MODEL_RESPONSE_RECEIVED,
                turn=1,
                duration_ms=12.5,
            )
        )
        recorder(
            make_event(
                AgentEventType.TOOL_EXECUTION_STARTED,
                turn=1,
                tool_name="lookup",
            )
        )
        recorder(
            make_event(
                AgentEventType.TOOL_EXECUTION_COMPLETED,
                turn=1,
                tool_name="lookup",
                duration_ms=2.5,
            )
        )
        recorder(make_event(AgentEventType.RUN_COMPLETED, turn=1))

        spans = {span.name: span for span in exporter.get_finished_spans()}
        assert set(spans) == {
            "agent.run",
            "agent.model_request",
            "agent.tool_execution",
        }
        root = spans["agent.run"]
        assert spans["agent.model_request"].parent.span_id == root.context.span_id
        assert spans["agent.tool_execution"].parent.span_id == root.context.span_id
        assert root.status.status_code == StatusCode.OK
        assert spans["agent.model_request"].attributes["duration_ms"] == 12.5
        assert spans["agent.tool_execution"].attributes["tool.name"] == "lookup"
        assert root.attributes == {"agent.run_id": "run-123"}
    finally:
        provider.shutdown()


def test_agent_recorder_marks_failed_tool_and_run_as_error():
    recorder, exporter, provider = make_recorder()
    try:
        recorder(make_event(AgentEventType.RUN_STARTED))
        recorder(
            make_event(
                AgentEventType.TOOL_EXECUTION_STARTED,
                turn=1,
                tool_name="lookup",
            )
        )
        recorder(
            make_event(
                AgentEventType.TOOL_EXECUTION_FAILED,
                turn=1,
                tool_name="lookup",
                error_type="TimeoutError",
            )
        )
        recorder(
            make_event(
                AgentEventType.RUN_FAILED,
                error_type="TimeoutError",
            )
        )

        spans = {span.name: span for span in exporter.get_finished_spans()}
        assert spans["agent.tool_execution"].status.status_code == StatusCode.ERROR
        assert spans["agent.run"].status.status_code == StatusCode.ERROR
        assert spans["agent.run"].attributes["agent.run_id"] == "run-123"
    finally:
        provider.shutdown()


def test_agent_recorder_ignores_events_without_an_active_run():
    recorder, exporter, provider = make_recorder()
    try:
        recorder(make_event(AgentEventType.RUN_COMPLETED))
        assert exporter.get_finished_spans() == ()
    finally:
        provider.shutdown()


def test_agent_recorder_does_not_export_prompt_or_tool_payloads():
    recorder, exporter, provider = make_recorder()
    try:
        recorder(make_event(AgentEventType.RUN_STARTED))
        recorder(
            make_event(
                AgentEventType.TOOL_EXECUTION_STARTED,
                turn=1,
                tool_name="lookup",
            )
        )
        recorder(
            make_event(
                AgentEventType.TOOL_EXECUTION_COMPLETED,
                turn=1,
                tool_name="lookup",
            )
        )
        recorder(make_event(AgentEventType.RUN_COMPLETED))

        spans = exporter.get_finished_spans()
        assert all(
            "prompt" not in span.attributes
            and "arguments" not in span.attributes
            and "result" not in span.attributes
            for span in spans
        )
    finally:
        provider.shutdown()
