# ADR-0016: Trace Model and Local Persistence

- Status: Proposed
- Date: 2026-11-29

## Context

The runtime already emits privacy-conscious lifecycle events, but those events are callback-only and do not provide a durable, hierarchical view across Agent, model, tool, and task work. Observability needs a provider-independent trace model before instrumentation and metrics are added.

## Decision

- Introduce immutable `TraceSpan` records with trace/span/parent IDs, kind, status, timestamps, and bounded scalar attributes.
- Provide `TraceStore` with in-memory and SQLite implementations.
- Redact values for sensitive attribute keys (credentials, tokens, prompts, message content, arguments, results, and common personal contact fields) before spans can be stored.
- Keep trace storage independent from Agent execution in this increment. Later increments will propagate trace context through Agent, Task, Worker, and tool execution.
- Use SQLite as a single-host persistence option; it is not a multi-host distributed trace backend.

## Consequences

- The model is provider-independent and introduces no runtime dependency.
- Span IDs are unique; duplicate inserts fail explicitly.
- Trace reads are ordered by start timestamp and span ID.
- Only scalar attributes are accepted; string values are bounded. Key-based redaction is a defense-in-depth measure, not a substitute for callers avoiding sensitive data.
- This increment does not yet auto-create spans, export OpenTelemetry, collect metrics, or guarantee trace retention/deletion policies.
