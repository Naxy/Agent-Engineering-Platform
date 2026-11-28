# ADR-0017: Agent Lifecycle Trace Instrumentation

- Status: Proposed
- Date: 2026-11-29

## Context

The trace foundation defines immutable spans and local stores, but it does not yet connect spans to actual Agent execution. Existing Agent lifecycle events already expose privacy-conscious boundaries for run, model request/response, and tool execution.

## Decision

- Add an optional `trace_store` dependency to `Agent`.
- Translate existing lifecycle events into a root Agent span and child Model / Tool spans.
- Use the Agent run ID as the trace ID; each span has a generated span ID and child spans reference the Agent span ID.
- Record only lifecycle metadata (turn, tool name, error type, timestamps); never record prompts, messages, tool arguments, or tool results.
- Keep tracing best-effort: trace persistence failures are logged and must not change Agent execution behavior.
- Support both fresh runs and resumed runs through the same lifecycle event path.

## Consequences and boundaries

- Tracing is opt-in; existing Agent construction remains compatible when no trace store is supplied.
- The recorder is in-process and keeps active span timing state in memory. A process crash can leave an incomplete trace; no recovery/finalization protocol is provided yet.
- A resumed execution may produce a new Agent root span under the same run/trace ID. Trace readers should allow multiple roots for resumed attempts until attempt-level correlation is added.
- Task / Worker spans, cross-process context propagation, structured logging, metrics, and OpenTelemetry export are not included.
- Trace store failures are intentionally non-fatal; operators must monitor the logging path and storage health separately.
