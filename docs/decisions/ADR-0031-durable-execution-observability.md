# ADR-0031: Durable Async Execution Observability

- Status: Proposed
- Date: 2026-12-01
- Scope: Phase 6

## Context

The platform already has provider-neutral traces, structured logging, low-cardinality metrics, Agent/Task/Worker instrumentation, and optional OpenTelemetry/OTLP export. The durable async path is implemented, but its dispatcher and queue lifecycle are not yet represented by one consistent diagnostic event/metric surface.

Rebuilding generic observability primitives would duplicate accepted architecture. The concrete gap is the operational lifecycle around persisted queue claims, lease renewal, retries, dead letters, worker execution, and finalization.

## Decision (proposed)

Extend existing observability contracts to cover the durable async dispatcher and queue. Add immutable metadata-only dispatch events, queue/dispatch measurements, bounded queue summary inspection, and end-to-end correlation using existing trace and OpenTelemetry conventions.

Telemetry remains optional, best-effort, and independent from correctness-critical queue/lease/checkpoint transactions.

## Constraints

- Never record prompt, user input, message bodies, tool arguments/results, raw payloads, credentials, or raw exception text.
- Never use run IDs, owner IDs, fencing tokens, or other unbounded identifiers as metric dimensions.
- Do not change queue lease, worker lease, fencing, checkpoint, retry, or unknown-outcome semantics merely to simplify instrumentation.
- Do not claim telemetry is a durable audit log; abrupt process loss can leave incomplete spans/events.
- Keep OpenTelemetry optional and the core vendor-neutral.
- SQLite remains single-host / multi-process, not a multi-host scheduler.

## Alternatives

- Rebuild general tracing/logging/metrics: rejected because those foundations already exist.
- Add a vendor-specific monitoring stack: rejected because it couples the core and expands deployment scope.
- Treat telemetry as part of queue transactions: rejected because observability failure must not block or alter correctness-critical execution.

## Consequences

The phase adds a small dispatch event contract and queue-level operational signals while reusing the existing recorders. Hosts retain responsibility for exporters, retention, alerting, dashboards, and access controls.

## Review

This ADR is proposed. Implementation should begin only after the Phase 6 scope and constraints are accepted.
