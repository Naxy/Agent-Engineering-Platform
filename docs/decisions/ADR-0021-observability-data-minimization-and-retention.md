# ADR-0021: Observability Data Minimization and Trace Retention

- Status: Proposed
- Date: 2026-11-29

## Context

Trace spans are persisted locally, but the store previously had no explicit deletion API. Attribute-key redaction is useful defense in depth, yet metadata size and retention also need enforceable boundaries. Structured logging and metrics intentionally use allowlists and are not persisted by this SDK's built-in recorders.

## Decision

- Bound trace, span, parent-span identifiers and span names to 128 characters.
- Continue accepting scalar attributes only, truncate string values to 256 characters, and redact sensitive-key values before persistence. Dotted key spellings are normalized for redaction checks.
- Add `delete_trace(trace_id)` and `delete_before(cutoff)` to both in-memory and SQLite trace stores. Both return the number of deleted spans.
- Require timezone-aware ISO-8601 cutoffs. SQLite compares instants with `julianday`, so timestamps with different UTC offsets are handled correctly.
- Keep retention scheduling outside the SDK. Applications choose their retention window and invoke cleanup.

## Consequences

- Applications can explicitly delete a trace or purge spans older than a cutoff without reaching into storage internals.
- SQLite deletion is transactional for each call; the SDK does not automatically schedule cleanup.
- Deletion from the live database does not erase backups, WAL remnants, filesystem snapshots, exports, or copies in external systems. Operators must define those policies separately.
- Structured logging handlers and external metrics backends own their persistence and retention. This SDK does not claim control over host log files or external telemetry systems.
- Key-based redaction cannot detect secrets embedded in arbitrary values under innocuous keys. Callers must continue to avoid placing prompts, messages, tool arguments/results, credentials, or personal data in telemetry.
- SQLite remains a single-host persistence option, not a multi-host distributed trace backend.
