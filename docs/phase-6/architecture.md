# Phase 6 · Durable Execution Observability

**Status:** Accepted — Phase 6.1–6.5 are merged. Local acceptance: 374 tests passed; Ruff passed; Phase 6.5 focused tests: 14 passed. GitHub Actions was unavailable under the current usage restriction; these are local verification results.

## Goal

Close the observability gap in the durable async execution path. Make a persisted run diagnosable from queue submission through claim, worker execution, retry/dead-letter, and finalization without rebuilding the platform's existing trace, logging, metrics, or OpenTelemetry foundations.

This phase extends existing provider-neutral contracts. It does not introduce a dashboard, telemetry backend, alerting service, or distributed scheduler.

## Existing foundation (do not duplicate)

The current `main` branch already provides:

- `TraceSpan` / `TraceStore`, including InMemory and SQLite stores, bounded metadata and deletion APIs.
- Agent lifecycle traces and independent Task / Worker traces.
- Structured logging with allowlisted fields and ContextVar correlation.
- Provider-neutral `MetricPoint` / `MetricsRecorder`, low-cardinality labels and best-effort recording.
- Optional OpenTelemetry Agent and Task span recorders, OTel metrics adapter, and OTLP Collector example.
- `AsyncAgentWorker` metadata-only trace, log and metric recording.
- AsyncAgent lifecycle events through its existing event handler.

Phase 6.1 and 6.2 expose metadata-only lifecycle events and queue metrics; Phase 6.3 adds native OpenTelemetry dispatch correlation; Phase 6.4 brings the existing aggregate and per-run diagnostics to the durable worker CLI without exposing task payloads or raw errors.

## Proposed workstreams

### 6.1 Durable dispatch event contract

Implemented: immutable, provider-neutral dispatch events for bounded lifecycle transitions, including:

- dispatch claim acquired / claim unavailable
- dispatch started / completed
- queue lease renewed / lost
- run lease contention / lost
- retry scheduled
- task dead-lettered
- dispatcher draining / stopped

Events may contain run ID, worker ID, queue fencing token, run fencing token, attempt number, status, error type, and elapsed durations. Never include user input, prompt, message bodies, tool arguments/results, or raw exception text.

Callbacks are optional and best-effort. A telemetry callback failure must never change queue ownership, checkpoint persistence, retry, or finalization semantics.

### 6.2 Dispatcher and queue metrics

Extend the existing `MetricsRecorder` path; do not add a second metrics API.

Phase 6.2 implementation adds:

- dispatch attempts and terminal outcomes
- dispatch execution duration
- first-claim queue wait duration
- queue lease renewal failures / lease loss
- retry and dead-letter counts
- queue state counts (pending / claimed / completed / dead) from transactionally maintained SQLite aggregate counters
- oldest pending / claimed task age from indexed lookups

Metric labels must remain low-cardinality and reuse the existing allowlist or a reviewed bounded extension. IDs, run IDs, owner IDs, fencing tokens, and exception messages must never become metric labels.

### 6.3 End-to-end trace correlation

Implemented in the current review slice using the existing optional OpenTelemetry SDK adapter.

- `OpenTelemetryDispatchTraceRecorder` wraps one public `AsyncRunDispatcher.run_once()` attempt in a native `dispatcher.run_once` span.
- The recorder can be supplied as the dispatcher's existing event handler; bounded lifecycle events are attached to the active dispatch span.
- OpenTelemetry Context propagation across the async call makes the existing `OpenTelemetryAgentTraceRecorder` create `agent.run` as a real child span. Model/tool spans remain children of the Agent run.
- Existing request/job context, when present, becomes the parent of the dispatch span. Without an ambient context, dispatch starts a root trace.
- IDs and fencing tokens remain trace attributes only, never metric dimensions. No internal TraceStore IDs are coerced into OTel IDs.
- The adapter is optional, best-effort, and does not own provider lifecycle. Host code must use the wrapper for each polling attempt and retain existing drain/shutdown ordering.

No parent-child relationship is synthesized between independent Task and Agent traces. OTel links remain deferred until a concrete workflow has both real SpanContexts. Crashed attempts may lack terminal telemetry; traces are not a durable audit log.

### 6.4 Operational inspection

Implemented in the current review slice. The durable worker CLI now exposes a bounded queue summary / inspection surface:

- aggregate counts by queue state
- oldest pending age / oldest claimed age where efficiently available
- attempt and last-error-type summary without raw payloads
- per-run status remains the source for detailed ownership/checkpoint metadata
- dead-letter inspection is capped at 100 rows and reports only sanitized error types

Do not expose user input or raw last_error strings in routine status output. The CLI extracts only a conservative exception-type token; unclassified text is rendered as `RecordedError`. Keep detailed manual reconciliation outside automatic retry decisions.

### 6.5 Fault-injection acceptance

Add deterministic tests for:

- queue claim contention and claim expiry
- queue lease renewal failure / lease loss
- run lease contention and loss
- retry and dead-letter outcomes
- telemetry callback/recorder exceptions
- cancellation and shutdown boundaries
- event ordering and correlation across dispatch and Agent lifecycle

Tests must prove that telemetry failure cannot affect fencing or queue correctness. No external model, Collector, or network is required for unit tests.

## Explicit non-goals

- No Prometheus server, Grafana dashboard, hosted telemetry backend, alert manager, or vendor lock-in.
- No replacement of existing TraceStore, MetricsRecorder, structured logging, or OTel adapters.
- No high-cardinality labels or business payload capture.
- No multi-host distributed queue or scheduler.
- No exactly-once side-effect guarantee, automatic unknown-outcome replay, or audit-log claim.
- No automatic retention scheduler; host applications remain responsible for backend retention and deletion.

## Acceptance criteria

1. A dispatch attempt can be reconstructed from metadata-only lifecycle events and correlated with the corresponding worker/Agent execution.
2. Queue wait, dispatch duration, retry, dead-letter, and lease-loss signals are observable through existing recorder abstractions.
3. Queue aggregate status is available without exposing payloads.
4. Telemetry failures are isolated and cannot alter lease/fencing/finalization outcomes.
5. Deterministic fault-injection tests cover ownership transitions and telemetry failure.
6. Operations documentation explains interpretation, limitations, retention ownership, and unknown external side-effect outcomes.

## Delivery sequence

- 6.1 event contract and dispatcher instrumentation
- 6.2 queue metrics and bounded aggregate inspection
- 6.3 OpenTelemetry correlation/export integration
- 6.4 CLI and operations guide (current review slice)
- 6.5 fault-injection acceptance and milestone report

Each implementation slice is a small PR. The Phase 6 acceptance PR remains a milestone review and is merged only after owner acceptance.

## Decisions requested

Review the scope and specifically confirm:

1. Keep Phase 6 focused on durable queue/dispatcher observability (recommended), rather than a general observability platform.
2. Keep the core API vendor-neutral and OpenTelemetry optional.
3. Keep queue inspection metadata-only and avoid exposing raw payloads/errors.
