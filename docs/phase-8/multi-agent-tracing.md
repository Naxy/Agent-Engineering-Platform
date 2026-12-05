# Phase 8.5 · Multi-Agent Execution Tracing

The Multi-Agent coordinator accepts an optional `TraceStore`. When configured, each
role execution attempt is recorded as a `SpanKind.TASK` span correlated by the
durable Multi-Agent execution ID.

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

Each role attempt creates one span:

| Field | Value |
| --- | --- |
| `trace_id` | Durable Multi-Agent execution ID |
| `name` | `multi_agent.task.execute` |
| `kind` | `task` |
| `status` | `ok` or `error` |
| `task_id` | Task identifier |
| `role` | Host-assigned role name |
| `execution_id` | Same as trace ID |
| `task_status` | Attempt outcome |
| `duration_ms` | Measured role execution and result-validation duration |
| `error_type` | Exception class only, when failed |

Retries create separate spans under the same trace ID. Spans are appended when an
attempt completes, so an abrupt process termination during a role call may leave no
span for that incomplete attempt. Durable task state and leases remain authoritative;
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

This slice adds per-role-attempt spans. It does not yet create a parent orchestration
span, capture provider token/cost usage, record scheduler queue/lease wait spans, or
export OpenTelemetry. Those are follow-up observability slices.
