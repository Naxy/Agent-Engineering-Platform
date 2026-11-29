# Observability End-to-End Demo

This demo connects the existing Agent, Task Execution Engine, Trace, Structured Logging, and Metrics components in one deterministic local run.

## Run it

From the repository root:

```bash
python -m pip install -e ".[dev]"
python examples/observability_end_to_end.py
```

The editable install is configured by the repository-root `pyproject.toml`; `agent_python/src` is the package source directory, not a standalone installable project.

No API key or network connection is needed. The provider and task executor are deterministic local fakes. The Agent tool only formats a greeting; the task performs an in-process string operation. Task state uses a temporary SQLite database that is removed when the demo exits. Trace spans and metric samples are held in memory.

## What to observe

1. **Structured logs** print JSON lines containing approved event fields and the shared `correlation_id`. Agent lifecycle logs include the run ID; task execution logs include plan/task/worker identifiers.
2. **Traces** are grouped by trace ID. The Agent run trace contains an Agent root and child model/tool spans. The Task execution trace is keyed by plan ID and contains a task span.
3. **Metrics** show Agent and Task counters/duration observations. Labels are intentionally limited to low-cardinality values such as event type and status. Run, trace, plan, task, worker, and correlation IDs are never metric labels.

The demo deliberately does not claim that the Agent run trace and Task plan trace are one distributed parent-child trace. They share an application-level correlation ID in logs; their trace IDs retain their separate namespaces.

## Limitations

- This is an in-process educational example, not a production deployment or benchmark.
- In-memory traces and metrics disappear at process exit.
- The temporary SQLite task store demonstrates local persistence during the run, not multi-host coordination.
- No OpenTelemetry exporter, dashboard, alerting, sampling, or external telemetry backend is configured.
- The correlation ID is diagnostic metadata only, never an authorization signal.
- Production task execution remains at-least-once around external side effects. Use stable idempotency keys and reconciliation; do not assume exactly-once execution.
