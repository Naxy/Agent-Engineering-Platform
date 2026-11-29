# ADR-0022: Unified Observability Correlation Context

- Status: Accepted
- Date: 2026-11-29

## Context

Trace, structured logging, and metrics had separate correlation behavior. Structured logging already had a private ContextVar, while Agent/Task/Worker logs manually supplied some identifiers. ContextVars also do not automatically cross newly-created threads or executor workers. Metrics must remain low-cardinality.

## Decision

1. Introduce a provider-neutral, allowlisted correlation ContextVar with scoped nesting and restoration.
2. Make `log_context` and `correlation_context` share the same context storage.
3. Expose a helper that captures the submitting thread's context and runs a callback in that snapshot inside an executor.
4. Preserve ID namespaces: Agent/Worker traces use run_id; Task traces use plan_id. Applications may bind a common correlation_id when they need cross-domain joins; the SDK does not invent parent-child trace relationships.
5. Keep all request/plan/task/worker/correlation IDs out of metrics labels. Continue using bounded low-cardinality dimensions only.

## Consequences

- Existing `log_context` callers remain compatible and gain interoperability with the shared context API.
- Applications can explicitly propagate correlation metadata to thread-pool work.
- Correlation metadata is diagnostic only, not an authorization source.
- This change does not add OpenTelemetry, exporters, distributed context propagation, persistent correlation storage, or automatic context propagation for arbitrary threads.
- Logs and traces remain best-effort side channels; metrics remain low-cardinality.
