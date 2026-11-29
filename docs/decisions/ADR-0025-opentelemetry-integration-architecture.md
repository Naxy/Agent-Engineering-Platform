# ADR-0025: OpenTelemetry Integration Architecture

- Status: Accepted
- Date: 2026-11-29
- Scope: Phase 3.1 · OpenTelemetry Integration

## Context

The platform already has provider-independent observability primitives:

- `TraceSpan` and `TraceStore` with in-memory and SQLite implementations.
- Agent and task lifecycle recorders that create hierarchical internal spans.
- `MetricPoint` and `MetricsRecorder`, with bounded, low-cardinality labels.
- Structured logging and explicit correlation context.

These primitives are useful for deterministic tests, local inspection, and teaching. They should not become coupled to a telemetry vendor or require an observability backend to run the Agent.

The platform needs a standard export path to external telemetry systems without replacing its existing local observability model.

## Decision

Adopt an optional OpenTelemetry SDK integration with OTLP export through an OpenTelemetry Collector.

### 1. Keep the core vendor-neutral

- Keep the existing `TraceSpan`, `TraceStore`, `MetricPoint`, and `MetricsRecorder` contracts stable.
- Keep InMemory and SQLite implementations available and independently usable.
- Put OpenTelemetry-specific code in an optional integration module, isolated from core imports.
- Expose explicit dependency injection for TracerProvider, MeterProvider, and exporters. Do not mutate process-global OpenTelemetry providers as an import side effect.
- Installing the base package must not require OpenTelemetry packages. Provide a documented optional extra for the SDK and OTLP exporter dependencies.

### 2. Use native OpenTelemetry instrumentation for export

The first integration will add OpenTelemetry lifecycle recorders alongside the existing internal recorders. They consume the same Agent and task lifecycle events and create native SDK spans.

This is preferred over trying to reinterpret completed internal `TraceSpan` objects as SDK-owned span instances. The SDK owns exported trace/span identifiers, context propagation, sampling, processors, and exporter lifecycle.

- Preserve the existing internal trace store and its IDs unchanged.
- Add internal identifiers such as run ID, task-plan ID, and task ID only as bounded diagnostic attributes when allowed by the attribute policy.
- Do not assume internal IDs are valid OpenTelemetry trace/span IDs, and do not perform lossy or collision-prone ID coercion.
- Preserve parent-child relationships within each native Agent trace and each native task trace.
- Agent and task traces remain independent traces. A shared `correlation_id` is an attribute for cross-trace search, not a parent-child relationship. Do not synthesize parentage between them.
- Use OpenTelemetry Links only in a future change if there is a concrete lifecycle requirement and both trace contexts are available.

### 3. Map metrics to SDK instruments

- Map `MetricKind.COUNTER` to OpenTelemetry Counter instruments.
- Map `MetricKind.OBSERVATION` to Histogram instruments, suitable for durations and distributions.
- Preserve the existing allowlist of label keys and value bounds. Never add run, trace, plan, task, worker, user, or other unbounded identifiers as metric dimensions.
- Cache instruments by validated metric name and use stable descriptions/units where defined.
- Keep metric recording best-effort: telemetry failures must not change Agent, queue, or task execution outcomes.

### 4. Export through OTLP Collector

- Use standard OTLP exporters; the Collector is the routing boundary between this platform and one or more observability backends.
- Keep backend/vendor configuration outside the core library.
- Make endpoint, protocol, headers, service resource attributes, and sampling configurable through explicit configuration or injected SDK providers.
- Never hard-code credentials. Do not log exporter headers or secret values.
- No Collector or external network is required for unit tests or the existing local demo.

### 5. Lifecycle, failure isolation, and security

- Provide explicit flush/shutdown hooks for SDK providers/exporters; do not rely on interpreter shutdown.
- Exporter failures must be isolated from core execution, consistent with the existing best-effort observability contract.
- Continue metadata-only instrumentation. Do not export prompts, message bodies, tool arguments/results, credentials, or raw user content.
- Apply bounded attribute keys/values and the existing sensitive-data redaction policy before export.
- Local SQLite trace retention and remote backend retention are separate policies; this integration does not silently change either policy.

## Consequences

- The base package remains usable without OpenTelemetry installed.
- Existing InMemory/SQLite stores remain deterministic and useful for tests and local development.
- Production deployments can export standard traces and metrics through an OTLP Collector without binding the platform to a specific backend.
- Internal trace IDs remain stable in local storage; exported OTel trace IDs are generated and managed by the SDK.
- Cross-trace correlation is performed with explicit attributes, not fabricated parent-child relationships.
- The integration adds lifecycle and shutdown responsibilities that must be exercised in tests and deployment examples.

## Implementation sequence

1. Add an optional OpenTelemetry dependency extra and configuration surface.
2. Add native Agent and task lifecycle span recorders with injected SDK providers.
3. Add a metrics recorder mapping counters and observations to SDK instruments.
4. Add deterministic tests using in-memory SDK exporters/readers; tests must not require a network or Collector.
5. Add an OTLP Collector deployment example and end-to-end verification in a later deployment phase.

## Alternatives considered

- Replace internal tracing and metrics with OpenTelemetry types: rejected because it couples the core and weakens deterministic local testing.
- Make the OpenTelemetry SDK a mandatory dependency: rejected because local/demo users should not need it.
- Coerce existing internal IDs into OpenTelemetry IDs: rejected because internal identifiers have no guaranteed OpenTelemetry format or width, and coercion can create collisions or misleading identity.
- Export telemetry directly to a vendor backend: rejected because OTLP Collector provides a standard, replaceable routing boundary.
