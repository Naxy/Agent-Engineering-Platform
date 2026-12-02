# Phase 6 · Durable Execution Observability

**Status:** Implementation slices 6.1–6.5 are complete in the current review branch; final Phase 6 milestone acceptance remains subject to owner review.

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

Phase 6.1 and 6.2 expose metadata-only lifecycle events and queue metrics; Phase 6.3 adds native OpenTelemetry dispatch correlation; Phase 6.4 brings the existing aggregate and per-run diagnostics to the durable worker CLI without exposing task payloads or raw errors. Phase 6.5 adds deterministic fault injection proving that event, metric, and OpenTelemetry recording failures do not alter retry, dead-letter, queue-lease fencing, or completion behavior.

## Implemented workstreams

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

Implemented using the existing optional OpenTelemetry SDK adapter.

- `OpenTelemetryDispatchTraceRecorder` wraps one public `AsyncRunDispatcher.run_once()` attempt in a native `dispatcher.run_once` span.
- The recorder can be supplied as the dispatcher's existing event handler; bounded lifecycle events are attached to the active dispatch span.
- OpenTelemetry Context propagation across the async call makes the existing `OpenTelemetryAgentTraceRecorder` create `agent.run` as a real child span. Model/tool spans remain children of the Agent run.
- Existing request/job context, when present, becomes the parent of the dispatch span. Without an ambient context, dispatch starts a root trace.
- IDs and fencing tokens remain trace attributes only, never metric dimensions. No internal TraceStore IDs are coerced into OTel IDs.
- The adapter is optional, best-effort, and does not own provider lifecycle. Host code must use the wrapper for each polling attempt and retain existing drain/shutdown ordering.

No parent-child relationship is synthesized between independent Task and Agent traces. OTel links remain deferred until a concrete workflow has both real SpanContexts. Crashed attempts may lack terminal telemetry; traces are not a durable audit log.

### 6.4 Operational inspection

Implemented. The durable worker CLI exposes a bounded queue summary / inspection surface:

- aggregate counts by queue state
- oldest pending age / oldest claimed age where efficiently available
- attempt and last-error-type summary without raw payloads
- per-run status remains the source for detailed ownership/checkpoint metadata
- dead-letter inspection is capped at 100 rows and reports only sanitized error types

Do not expose user input or raw last_error strings in routine status output. The CLI extracts only a conservative exception-type token; unclassified text is rendered as `RecordedError`. Keep detailed manual reconciliation outside automatic retry decisions.

### 6.5 Fault-injection acceptance

Implemented in `docs/phase-6/fault-injection-acceptance.md` and `tests/test_phase6_fault_injection.py`.

Deterministic tests inject:

- event callback failures and MetricsRecorder failures together with run-lease contention and retry
- event callback failures and MetricsRecorder failures on an unknown tool outcome, verifying dead-letter behavior and no automatic replay
- event callback failures and MetricsRecorder failures during queue lease loss, verifying that stale execution cannot commit a checkpoint or finalize the queue task
- OpenTelemetry span event recording failure, verifying that the adapter contains the exception

The wider test suite continues to cover claim contention/expiry, ownership takeover, run-lease loss, retry/dead-letter transitions, cancellation/shutdown boundaries, event ordering, and trace correlation. These unit tests require no external model, Collector, or network.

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

- 6.1 event contract and dispatcher instrumentation — merged
- 6.2 queue metrics and bounded aggregate inspection — merged
- 6.3 OpenTelemetry correlation/export integration — merged
- 6.4 CLI and operations guide — merged
- 6.5 fault-injection acceptance — current review branch

The implementation slices are delivered as small PRs. The final Phase 6 milestone acceptance remains a separate owner-review checkpoint and is not merged without owner acceptance.

## Validation record

- Phase 6.4 local validation: 374 pytest tests passed; Ruff passed; queue summary, per-run status, and dead-letter CLI inspection passed.
- GitHub Actions is unavailable in the current account state. Local validation is recorded as local validation and is not represented as a successful CI run.
- Phase 6.5 fault-injection validation is pending execution against this review branch.

## Final milestone review

The final Phase 6 acceptance review should confirm the combined 6.1–6.5 behavior, the metadata-only privacy boundary, best-effort telemetry semantics, and the documented single-host/unknown-outcome limitations.
