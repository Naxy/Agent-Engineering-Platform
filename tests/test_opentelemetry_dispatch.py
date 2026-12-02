"""OpenTelemetry correlation tests for durable async dispatch."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent_engineering.dispatch_events import DispatchEvent, DispatchEventType
from agent_engineering.runtime import AgentEvent, AgentEventType

try:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
except ImportError:
    pytest.skip("OpenTelemetry SDK extra is not installed", allow_module_level=True)

from agent_engineering.integrations.opentelemetry import (
    OpenTelemetryAgentTraceRecorder,
    OpenTelemetryDispatchTraceRecorder,
)


class _FakeDispatcher:
    def __init__(self, dispatch_recorder, agent_recorder) -> None:
        self.dispatch_recorder = dispatch_recorder
        self.agent_recorder = agent_recorder

    async def run_once(self):
        self.dispatch_recorder(
            DispatchEvent.create(
                DispatchEventType.CLAIM_ACQUIRED,
                dispatcher_id="dispatcher-test",
                run_id="run-test",
                worker_id="worker-test",
                attempt=1,
                queue_lease_token=7,
                status="claimed",
            )
        )
        self.agent_recorder(
            AgentEvent.create(
                run_id="run-test",
                event_type=AgentEventType.RUN_STARTED,
            )
        )
        self.agent_recorder(
            AgentEvent.create(
                run_id="run-test",
                event_type=AgentEventType.RUN_COMPLETED,
            )
        )
        self.dispatch_recorder(
            DispatchEvent.create(
                DispatchEventType.DISPATCH_COMPLETED,
                dispatcher_id="dispatcher-test",
                run_id="run-test",
                worker_id="worker-test",
                attempt=1,
                queue_lease_token=7,
                status="completed",
                duration_ms=12.5,
            )
        )
        return SimpleNamespace(
            task=SimpleNamespace(
                run_id="run-test",
                attempts=1,
                status=SimpleNamespace(value="completed"),
            ),
            error=None,
        )


def test_dispatch_span_correlates_agent_run_and_dispatch_events():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    dispatch_recorder = OpenTelemetryDispatchTraceRecorder(provider)
    agent_recorder = OpenTelemetryAgentTraceRecorder(provider)
    dispatcher = _FakeDispatcher(dispatch_recorder, agent_recorder)

    tracer = provider.get_tracer("test.request")
    with tracer.start_as_current_span("http.request") as request_span:
        asyncio.run(dispatch_recorder.run_once(dispatcher))

    spans = exporter.get_finished_spans()
    by_name = {span.name: span for span in spans}
    dispatch_span = by_name["dispatcher.run_once"]
    agent_span = by_name["agent.run"]

    assert dispatch_span.parent.span_id == request_span.get_span_context().span_id
    assert agent_span.parent.span_id == dispatch_span.context.span_id
    assert dispatch_span.attributes["run.id"] == "run-test"
    assert dispatch_span.attributes["queue.status"] == "completed"
    event_names = {event.name for event in dispatch_span.events}
    assert "dispatch.claim_acquired" in event_names
    assert "dispatch.completed" in event_names
    claim_event = next(
        event
        for event in dispatch_span.events
        if event.name == "dispatch.claim_acquired"
    )
    assert claim_event.attributes["queue.lease_token"] == 7
    assert "user_input" not in dispatch_span.attributes
    assert "tool.arguments" not in dispatch_span.attributes

    provider.shutdown()


def test_dispatch_trace_records_exception_type_without_exception_message():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    recorder = OpenTelemetryDispatchTraceRecorder(provider)

    class BrokenDispatcher:
        async def run_once(self):
            raise RuntimeError("sensitive task payload must not be exported")

    with pytest.raises(RuntimeError):
        asyncio.run(recorder.run_once(BrokenDispatcher()))

    span = exporter.get_finished_spans()[0]
    assert span.name == "dispatcher.run_once"
    assert span.attributes["error.type"] == "RuntimeError"
    assert "sensitive task payload" not in str(span.attributes)
    assert "sensitive task payload" not in str(span.events)

    provider.shutdown()


def test_dispatch_event_recorder_exports_standalone_lifecycle_events():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    recorder = OpenTelemetryDispatchTraceRecorder(provider)
    recorder(
        DispatchEvent.create(
            DispatchEventType.STOPPED,
            dispatcher_id="dispatcher-test",
            status="stopped",
        )
    )
    provider.shutdown()

    span = exporter.get_finished_spans()[0]
    assert span.name == "dispatcher.lifecycle_event"
    assert span.events[0].name == "dispatcher.stopped"
    assert span.events[0].attributes["dispatch.status"] == "stopped"



def test_dispatch_event_recorder_failure_is_best_effort(monkeypatch):
    from agent_engineering.integrations import opentelemetry as adapter

    class BrokenSpan:
        def is_recording(self):
            return True

        def add_event(self, name, attributes=None):
            raise RuntimeError("span exporter unavailable")

    monkeypatch.setattr(adapter.trace, "get_current_span", lambda: BrokenSpan())
    recorder = OpenTelemetryDispatchTraceRecorder()
    event = DispatchEvent.create(
        DispatchEventType.DISPATCH_COMPLETED,
        dispatcher_id="dispatcher-test",
        run_id="private-run-id",
        status="completed",
    )

    # A telemetry SDK/exporter failure must not escape into dispatcher execution.
    recorder(event)
