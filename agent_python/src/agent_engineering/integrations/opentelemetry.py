"""OpenTelemetry adapters for Agent lifecycle events.

Importing this module requires the optional `otel` dependency extra.
"""

from __future__ import annotations

import logging
import math
from threading import RLock

try:
    from opentelemetry import trace
    from opentelemetry.metrics import Counter, Histogram, Meter, MeterProvider
    from opentelemetry.trace import Span, Status, StatusCode, Tracer, TracerProvider
except ImportError as exc:  # pragma: no cover - exercised in base-install tests
    raise ImportError(
        "OpenTelemetry integration requires the optional dependencies; "
        "install agent-engineering-platform[otel]"
    ) from exc

from agent_engineering.dispatch_events import DispatchEvent
from agent_engineering.metrics import MetricKind, MetricPoint, MetricsRecorder
from agent_engineering.runtime import AgentEvent, AgentEventType
from agent_engineering.task_execution import TaskExecutionEvent, TaskExecutionEventType

logger = logging.getLogger(__name__)


class OpenTelemetryAgentTraceRecorder:
    """Translate Agent lifecycle events into native OpenTelemetry spans.

    The recorder owns spans it creates, but does not own or shut down the
    injected TracerProvider. Provider flush/shutdown remains an application
    lifecycle responsibility.
    """

    def __init__(
        self,
        tracer_provider: TracerProvider | None = None,
        *,
        tracer_name: str = "agent_engineering.agent",
        tracer_version: str | None = None,
    ) -> None:
        if not isinstance(tracer_name, str) or not tracer_name.strip():
            raise ValueError("tracer_name must be a non-empty string")
        provider = tracer_provider or trace.get_tracer_provider()
        self._tracer: Tracer = provider.get_tracer(tracer_name, tracer_version)
        self._runs: dict[str, Span] = {}
        self._model_spans: dict[tuple[str, int], Span] = {}
        self._tool_spans: dict[tuple[str, int, str], Span] = {}
        self._lock = RLock()

    def __call__(self, event: AgentEvent) -> None:
        """Record one event; telemetry errors are deliberately best-effort."""
        try:
            self._record(event)
        except Exception as exc:  # telemetry must never affect Agent execution
            logger.warning(
                "OpenTelemetry Agent recorder failed: error_type=%s",
                type(exc).__name__,
            )

    def _record(self, event: AgentEvent) -> None:
        with self._lock:
            event_type = event.event_type
            run_id = event.run_id

            if event_type == AgentEventType.RUN_STARTED:
                previous = self._runs.pop(run_id, None)
                if previous is not None:
                    previous.end()
                self._end_children(run_id)
                self._runs[run_id] = self._tracer.start_span(
                    "agent.run",
                    attributes={"agent.run_id": run_id},
                )
                return

            parent = self._runs.get(run_id)
            if parent is None:
                return

            if event_type == AgentEventType.MODEL_REQUEST_STARTED:
                if event.turn is None:
                    return
                key = (run_id, event.turn)
                previous = self._model_spans.pop(key, None)
                if previous is not None:
                    previous.end()
                self._model_spans[key] = self._tracer.start_span(
                    "agent.model_request",
                    context=trace.set_span_in_context(parent),
                    attributes=self._attributes(event),
                )
                return

            if event_type == AgentEventType.MODEL_RESPONSE_RECEIVED:
                if event.turn is not None:
                    self._finish_child(
                        self._model_spans.pop((run_id, event.turn), None),
                        event,
                    )
                return

            if event_type == AgentEventType.TOOL_EXECUTION_STARTED:
                if event.turn is None or not event.tool_name:
                    return
                key = (run_id, event.turn, event.tool_name)
                previous = self._tool_spans.pop(key, None)
                if previous is not None:
                    previous.end()
                attributes = self._attributes(event)
                attributes["tool.name"] = event.tool_name
                self._tool_spans[key] = self._tracer.start_span(
                    "agent.tool_execution",
                    context=trace.set_span_in_context(parent),
                    attributes=attributes,
                )
                return

            if event_type in (
                AgentEventType.TOOL_EXECUTION_COMPLETED,
                AgentEventType.TOOL_EXECUTION_FAILED,
            ):
                if event.turn is not None and event.tool_name:
                    key = (run_id, event.turn, event.tool_name)
                    self._finish_child(self._tool_spans.pop(key, None), event)
                return

            if event_type in (AgentEventType.RUN_COMPLETED, AgentEventType.RUN_FAILED):
                self._finish_child(parent, event)
                self._runs.pop(run_id, None)
                self._end_children(run_id)

    @staticmethod
    def _attributes(event: AgentEvent) -> dict[str, str | int | float]:
        attributes: dict[str, str | int | float] = {}
        if event.run_id:
            attributes["agent.run_id"] = event.run_id[:256]
        if event.turn is not None:
            attributes["agent.turn"] = event.turn
        if event.tool_name:
            attributes["tool.name"] = event.tool_name[:256]
        if event.duration_ms is not None and math.isfinite(event.duration_ms):
            attributes["duration_ms"] = event.duration_ms
        if event.error_type:
            attributes["error.type"] = event.error_type[:128]
        return attributes

    @staticmethod
    def _finish_child(span: Span | None, event: AgentEvent) -> None:
        if span is None:
            return
        if event.duration_ms is not None and math.isfinite(event.duration_ms):
            span.set_attribute("duration_ms", event.duration_ms)
        if event.error_type:
            span.set_attribute("error.type", event.error_type[:128])
        if event.event_type in (
            AgentEventType.TOOL_EXECUTION_FAILED,
            AgentEventType.RUN_FAILED,
        ):
            span.set_status(Status(StatusCode.ERROR, event.error_type or "operation failed"))
        else:
            span.set_status(Status(StatusCode.OK))
        span.end()

    def _end_children(self, run_id: str) -> None:
        for mapping in (self._model_spans, self._tool_spans):
            keys = [key for key in mapping if key[0] == run_id]
            for key in keys:
                span = mapping.pop(key)
                span.end()

class OpenTelemetryTaskTraceRecorder:
    """Translate task lifecycle events into independent native OTel task spans."""

    def __init__(
        self,
        tracer_provider: TracerProvider | None = None,
        *,
        tracer_name: str = "agent_engineering.task",
        tracer_version: str | None = None,
    ) -> None:
        if not isinstance(tracer_name, str) or not tracer_name.strip():
            raise ValueError("tracer_name must be a non-empty string")
        provider = tracer_provider or trace.get_tracer_provider()
        self._tracer: Tracer = provider.get_tracer(tracer_name, tracer_version)
        self._spans: dict[tuple[str, str, str, int], Span] = {}
        self._lock = RLock()

    def __call__(self, event: TaskExecutionEvent) -> None:
        """Record one task event without allowing telemetry failures to escape."""
        try:
            self._record(event)
        except Exception as exc:
            logger.warning(
                "OpenTelemetry Task recorder failed: error_type=%s",
                type(exc).__name__,
            )

    def _record(self, event: TaskExecutionEvent) -> None:
        key = (
            event.plan_id,
            event.task_id,
            event.worker_id,
            event.fencing_token,
        )
        with self._lock:
            if event.event_type == TaskExecutionEventType.EXECUTION_STARTED:
                previous = self._spans.pop(key, None)
                if previous is not None:
                    previous.end()
                self._spans[key] = self._tracer.start_span(
                    "task.execute",
                    attributes={
                        "task.plan_id": event.plan_id[:256],
                        "task.id": event.task_id[:256],
                        "worker.id": event.worker_id[:256],
                        "task.fencing_token": event.fencing_token,
                    },
                )
                return

            span = self._spans.pop(key, None)
            if span is None:
                return
            if event.status:
                span.set_attribute("task.execution_status", event.status[:64])
            if event.task_status:
                span.set_attribute("task.status", event.task_status[:64])
            if event.duration_ms is not None and math.isfinite(event.duration_ms):
                span.set_attribute("duration_ms", event.duration_ms)
            if event.error_type:
                span.set_attribute("error.type", event.error_type[:128])
            if event.status == "error":
                span.set_status(
                    Status(StatusCode.ERROR, event.error_type or "task execution failed")
                )
            else:
                span.set_status(Status(StatusCode.OK))
            span.end()


class OpenTelemetryMetricsRecorder(MetricsRecorder):
    """Map vendor-neutral MetricPoints to injected OpenTelemetry instruments."""

    def __init__(
        self,
        meter_provider: MeterProvider,
        *,
        meter_name: str = "agent_engineering.metrics",
        meter_version: str | None = None,
    ) -> None:
        if not isinstance(meter_name, str) or not meter_name.strip():
            raise ValueError("meter_name must be a non-empty string")
        if meter_provider is None:
            raise ValueError("meter_provider is required")
        self._meter: Meter = meter_provider.get_meter(meter_name, meter_version)
        self._instruments: dict[tuple[str, MetricKind], Counter | Histogram] = {}
        self._lock = RLock()

    def record(self, point: MetricPoint) -> None:
        """Record a metric sample; SDK/exporter failures are best-effort."""
        if not isinstance(point, MetricPoint):
            raise TypeError("point must be a MetricPoint")
        try:
            instrument = self._instrument(point)
            attributes = dict(point.labels)
            if point.kind == MetricKind.COUNTER:
                instrument.add(point.value, attributes=attributes)  # type: ignore[union-attr]
            else:
                instrument.record(point.value, attributes=attributes)  # type: ignore[union-attr]
        except Exception as exc:
            logger.warning(
                "OpenTelemetry metric recording failed: metric=%s error_type=%s",
                point.name,
                type(exc).__name__,
            )

    def _instrument(self, point: MetricPoint) -> Counter | Histogram:
        key = (point.name, point.kind)
        with self._lock:
            existing = self._instruments.get(key)
            if existing is not None:
                return existing
            unit = "ms" if point.name.endswith("duration_ms") else "1"
            description = f"{point.kind.value} metric {point.name}"
            if point.kind == MetricKind.COUNTER:
                instrument = self._meter.create_counter(
                    point.name,
                    unit=unit,
                    description=description,
                )
            else:
                instrument = self._meter.create_histogram(
                    point.name,
                    unit=unit,
                    description=description,
                )
            self._instruments[key] = instrument
            return instrument



class OpenTelemetryDispatchTraceRecorder:
    """Correlate one durable dispatcher attempt with nested Agent spans.

    Pass this object as the dispatcher's optional event_handler, then execute
    each claim attempt through await recorder.run_once(dispatcher). The wrapper
    activates a native OTel span across the await; AsyncAgent's existing Agent
    recorder automatically creates its run span beneath it.
    """

    def __init__(
        self,
        tracer_provider: TracerProvider | None = None,
        *,
        tracer_name: str = "agent_engineering.dispatcher",
        tracer_version: str | None = None,
    ) -> None:
        if not isinstance(tracer_name, str) or not tracer_name.strip():
            raise ValueError("tracer_name must be a non-empty string")
        provider = tracer_provider or trace.get_tracer_provider()
        self._tracer: Tracer = provider.get_tracer(tracer_name, tracer_version)

    def __call__(self, event: DispatchEvent) -> None:
        """Attach a metadata-only dispatcher event to the active attempt span."""
        try:
            if not isinstance(event, DispatchEvent):
                raise TypeError("event must be a DispatchEvent")
            span = trace.get_current_span()
            if span.is_recording():
                self._add_event(span, event)
            else:
                # Lifecycle events emitted outside run_once (for example
                # DRAINING/STOPPED) remain observable without false parentage.
                with self._tracer.start_as_current_span(
                    "dispatcher.lifecycle_event"
                ) as event_span:
                    self._add_event(event_span, event)
        except Exception as exc:
            logger.warning(
                "OpenTelemetry Dispatcher recorder failed: error_type=%s",
                type(exc).__name__,
            )

    @staticmethod
    def _add_event(span: Span, event: DispatchEvent) -> None:
        attributes: dict[str, str | int | float] = {
            "dispatch.event_type": event.event_type.value,
        }
        for key, value, limit in (
            ("dispatcher.id", event.dispatcher_id, 256),
            ("worker.id", event.worker_id, 256),
            ("run.id", event.run_id, 256),
            ("dispatch.status", event.status, 64),
            ("error.type", event.error_type, 128),
        ):
            if value:
                attributes[key] = value[:limit]
        if event.attempt is not None:
            attributes["dispatch.attempt"] = event.attempt
        if event.queue_lease_token is not None:
            attributes["queue.lease_token"] = event.queue_lease_token
        if event.duration_ms is not None and math.isfinite(event.duration_ms):
            attributes["duration_ms"] = event.duration_ms
        span.add_event(event.event_type.value, attributes=attributes)

    async def run_once(self, dispatcher: object) -> object:
        """Run one dispatcher claim attempt inside an active OTel span.

        This method deliberately wraps the dispatcher's public run_once method
        rather than changing core dispatcher behavior or importing OTel from
        the core runtime.
        """
        run_once = getattr(dispatcher, "run_once", None)
        if not callable(run_once):
            raise TypeError("dispatcher must provide an async run_once() method")
        with self._tracer.start_as_current_span("dispatcher.run_once") as span:
            try:
                result = await run_once()
                if result is None:
                    span.set_attribute("dispatch.outcome", "idle")
                    span.set_status(Status(StatusCode.OK))
                    return result

                task = getattr(result, "task", None)
                if task is not None:
                    run_id = getattr(task, "run_id", None)
                    attempts = getattr(task, "attempts", None)
                    status = getattr(task, "status", None)
                    status_value = getattr(status, "value", status)
                    if isinstance(run_id, str):
                        span.set_attribute("run.id", run_id[:256])
                    if isinstance(attempts, int) and not isinstance(attempts, bool):
                        span.set_attribute("dispatch.attempt", attempts)
                    if isinstance(status_value, str):
                        span.set_attribute("queue.status", status_value[:64])

                error = getattr(result, "error", None)
                if error is not None:
                    span.set_attribute("dispatch.has_error", True)
                    span.set_status(
                        Status(StatusCode.ERROR, "dispatch attempt reported an error")
                    )
                else:
                    span.set_status(Status(StatusCode.OK))
                return result
            except BaseException as exc:
                # Record only the exception type; exception text may contain
                # task data or provider details and is intentionally omitted.
                span.set_attribute("error.type", type(exc).__name__[:128])
                span.set_status(Status(StatusCode.ERROR, type(exc).__name__[:128]))
                raise
