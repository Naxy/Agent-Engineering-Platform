# Phase 6.3 · OpenTelemetry Dispatch Correlation

## Purpose

Phase 6.3 connects durable dispatcher lifecycle telemetry to the existing
OpenTelemetry Agent spans. It reuses the optional SDK integration and does not
change the vendor-neutral core contracts, queue ownership, fencing, checkpoint,
retry, or unknown-outcome behavior.

## Correlation model

A host may already have an active request/job span. The dispatch adapter creates
a native dispatcher.run_once span beneath that active context. While the
dispatcher attempt is running, its event callback adds bounded lifecycle events
to that span. The existing OpenTelemetryAgentTraceRecorder starts agent.run
while the dispatcher span is active, so the Agent run becomes a real child span.
Existing model and tool spans remain children of the Agent run.

    incoming request / job span
    └── dispatcher.run_once
        ├── dispatch.claim_acquired (event)
        ├── dispatch.started (event)
        ├── agent.run
        │   ├── agent.model_request
        │   └── agent.tool_execution
        └── dispatch.completed (event)

This relationship is created by the OpenTelemetry Context API across the async
call. It is not inferred from matching IDs or timestamps. If there is no
ambient request context, the dispatcher span is a root span. If the Agent
recorder is not installed, the dispatcher span still records dispatch events
and outcome metadata.

## Usage

Install the optional SDK dependencies:

    python -m pip install -e ".[otel]"

Inject one SDK provider into both recorders. Pass the dispatch recorder as the
dispatcher event handler and use its run_once wrapper for each claim attempt:

    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

    from agent_engineering.integrations.opentelemetry import (
        OpenTelemetryAgentTraceRecorder,
        OpenTelemetryDispatchTraceRecorder,
    )

    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))

    agent_trace = OpenTelemetryAgentTraceRecorder(tracer_provider)
    dispatch_trace = OpenTelemetryDispatchTraceRecorder(tracer_provider)

    # Configure AsyncAgent(event_handler=agent_trace), then construct the worker.
    dispatcher = AsyncRunDispatcher(
        queue=queue,
        agent=agent,
        worker=worker,
        owner_id="dispatcher-a",
        event_handler=dispatch_trace,
    )

    # Use inside the host's existing request/job context.
    outcome = await dispatch_trace.run_once(dispatcher)

    # The host owns the injected provider lifecycle.
    tracer_provider.force_flush()
    tracer_provider.shutdown()

For a long-running host, call dispatch_trace.run_once(dispatcher) from the
host's polling loop rather than calling dispatcher.run_once() directly.
This keeps each claim attempt in its own span and preserves the dispatcher's
existing shutdown/drain ownership.

## Span and event attributes

The adapter records only bounded diagnostic metadata:

- dispatcher, worker, and run identifiers as trace attributes (never metric labels)
- attempt number and queue lease token
- bounded event type, status, error type, and duration
- final queue status and whether the dispatch result reports an error

It never exports task input, prompts, messages, tool arguments/results, raw
exception text, credentials, or provider response bodies. Exception handling
records only the exception class name.

Queue/dispatcher metrics continue through the existing
OpenTelemetryMetricsRecorder; identifiers and fencing tokens are not added
to metric dimensions. Internal TraceStore IDs remain independent of SDK trace
and span IDs.

## Failure and lifecycle boundaries

- The integration is optional and requires the otel extra; core imports do
  not load OpenTelemetry.
- The dispatch adapter is best-effort. Event recording failures are isolated
  from queue execution. Events emitted outside a run_once span (such as
  DRAINING/STOPPED) receive standalone diagnostic spans without inferred
  parentage. A dispatcher exception is recorded by type and then re-raised
  unchanged.
- The adapter does not own the injected TracerProvider. The host must flush and
  shut it down at its application lifecycle boundary.
- A process crash can prevent spans/events from being exported. OTel remains
  diagnostic telemetry, not a durable audit log or recovery source.
- The wrapper covers one run_once attempt. Hosts using the wrapper should
  retain their existing polling, ingress-stop, graceful-drain, and shutdown
  ordering.
- No parent-child relationship is synthesized between independent task traces
  and Agent traces. Future cross-trace links require both real SpanContexts.

## Validation

Unit tests use the SDK's in-memory span exporter. They verify the parent chain,
dispatcher lifecycle events, bounded metadata, and exception-message omission
without requiring an OTLP Collector or network access.
