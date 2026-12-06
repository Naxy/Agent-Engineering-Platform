# Phase 8.5 · Multi-Agent Execution Tracing

The Multi-Agent coordinator accepts an optional `TraceStore`. When configured, each
resume cycle creates a parent `SpanKind.AGENT` span, and each role execution attempt
is recorded as a child `SpanKind.TASK` span correlated by the durable Multi-Agent
execution ID.

## Usage

```python
from agent_engineering import (
    MultiAgentCoordinator,
    SQLiteTaskExecutionStore,
    SQLiteTraceStore,
)

coordinator = MultiAgentCoordinator(
    SQLiteTaskExecutionStore("agent.sqlite"),
    role_registry,
    owner_id="worker-a",
    trace_store=SQLiteTraceStore("agent.sqlite"),
)
report = coordinator.run(plan, assignments)
spans = SQLiteTraceStore("agent.sqlite").get_trace(report.execution_id)
```

The trace store may share the same SQLite file or use a separate database. Sharing
the database is convenient for local deployments; separate stores allow independent
retention and operational ownership.

## Span contract

Each resume cycle creates one parent span named `multi_agent.execution.resume`.
Role attempts create child spans named `multi_agent.task.execute`. The scheduler also
records `multi_agent.scheduler.dispatch` and `multi_agent.scheduler.wait` internal
spans under the same parent to expose claim/dispatch batches and worker wait periods:

| Field | Value |
| --- | --- |
| `trace_id` | Durable Multi-Agent execution ID |
| `parent_span_id` | Resume-cycle parent span ID |
| `name` | `multi_agent.task.execute` |
| `kind` | `task` |
| `status` | `ok` or `error` |
| `task_id` | Task identifier |
| `role` | Host-assigned role name |
| `execution_id` | Same as trace ID |
| `task_status` | Attempt outcome |
| `duration_ms` | Measured role execution and result-validation duration |
| `error_type` | Exception class only, when failed |

Scheduler spans contain only claimed-task counts, active/remaining worker counts,
configured parallelism, and measured duration. They do not contain task descriptions,
results, prompts, or provider responses.

Retries create separate child spans under the same trace ID. Each resume cycle has a
separate parent span; the parent records the cycle outcome and duration. Spans are
appended when an attempt or resume cycle completes, so an abrupt process termination
may leave no span for the incomplete attempt or cycle. Durable task state and leases remain authoritative;
traces are diagnostic and are not used to decide recovery or task completion.

## Privacy and failure isolation

The coordinator records identifiers, role names, status, duration, and bounded error
type only. It does not record task descriptions, dependency results, model prompts,
provider responses, or exception messages. The existing TraceSpan attribute sanitizer
continues to redact sensitive attribute names and truncate string values.

Tracing is optional. If the configured trace store fails to append a span, the task
outcome is unchanged. Trace persistence must never become a prerequisite for task
execution or finalization.

## Limits

This slice records parent resume-cycle spans, per-role-attempt child spans, and local
scheduler dispatch/wait spans. It does not yet capture provider token/cost usage,
individual lease acquisition/renewal timing, durable queue wait across process
restarts, or export OpenTelemetry. Those are follow-up observability slices.
