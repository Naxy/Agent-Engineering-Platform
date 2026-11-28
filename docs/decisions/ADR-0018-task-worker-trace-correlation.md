# ADR-0018: Task and Worker Trace Correlation

- Status: Proposed
- Date: 2026-11-29

## Context

Agent lifecycle spans are now recorded under the Agent run ID. Task execution and Agent Worker lease ownership are not yet visible in the trace store, making it difficult to correlate orchestration activity with execution outcomes.

## Decision

- Add optional TraceStore injection to TaskExecutionEngine and AgentWorker.
- Emit a completed `task.execute` span for each task execution, using the task plan ID as trace ID and recording plan/task/worker identifiers, fencing token, and final task state.
- Emit a `worker.resume` span for each acquired Worker lease and resume attempt, using the Agent run ID as trace ID and recording worker ID and fencing token.
- Record metadata only. Do not capture task descriptions, task results, Agent messages, prompts, or external payloads.
- Treat tracing as best-effort. TraceStore errors are logged and must not alter task or Agent Worker execution semantics.
- Keep existing constructor and execution APIs backward compatible when no TraceStore is supplied.

## Consequences and boundaries

- Worker spans share the Agent run ID trace namespace, so they can be queried alongside Agent spans. They are currently separate root spans; explicit parent-child context propagation is deferred.
- Task spans use plan ID as trace ID. Cross-linking plan traces with Agent run traces requires an application-level correlation identifier and is not inferred.
- Span state is emitted when the execution attempt ends; process crashes may leave no span for an interrupted attempt.
- SQLite TraceStore remains single-host persistence. No distributed collector, OpenTelemetry export, metrics, or retention/deletion policy is added.
- Lease fencing metadata is diagnostic; downstream systems must still enforce fencing tokens and idempotency for external side effects.
