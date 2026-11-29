# ADR-0023: End-to-End Observability Demonstration

- Status: Accepted
- Date: 2026-11-29

## Context

The Phase 2 observability primitives need a runnable example that demonstrates how Agent and Task execution produce structured logs, traces, and metrics without requiring provider credentials or external services.

## Decision

Add a deterministic example using a fake LLM provider, a local function tool, a local task executor, an in-memory trace store, an in-memory metrics recorder, and a temporary SQLite task execution store.

The example prints structured JSON log events, trace span summaries grouped by their existing trace IDs, and metric samples with only the existing low-cardinality labels.

## Consequences

- The example can run offline and cannot trigger real business side effects.
- It demonstrates the difference between an Agent run trace and a Task plan trace; an application-level correlation ID links their logs without inventing a cross-trace parent-child relationship.
- The example is educational, not a production telemetry deployment. It does not add exporters, dashboards, alerting, or persistence for in-memory telemetry.
- It reinforces the at-least-once task execution boundary and the need for idempotency/reconciliation for external effects.
