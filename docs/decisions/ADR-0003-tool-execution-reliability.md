# ADR-0003: Tool Execution Reliability and Idempotency Ledger

- Status: Accepted for Phase 1 implementation
- Date: 2026-11-24

## Context

Agent checkpoints make the conversation state recoverable, but a process can crash after a tool has performed an external side effect and before the corresponding tool message is saved. Replaying the pending call blindly can duplicate payments, messages, writes, or other side effects.

A local database transaction cannot atomically include arbitrary external systems. Therefore the platform must distinguish a confirmed result from an ambiguous in-flight execution and must not claim exactly-once delivery.

## Decision

1. Derive a stable idempotency key from `run_id` and `tool_call_id`. Do not derive it from arguments: two separate calls with identical arguments may be legitimate independent operations.
2. Persist a `RUNNING` execution record before invoking a tool.
3. Persist `SUCCEEDED` and the serialized tool result before appending the tool message to the Agent checkpoint. A resumed Agent reuses this result.
4. If a restarted Agent finds `RUNNING`, raise `ToolOutcomeUnknown` and preserve the Agent checkpoint as RUNNING. Do not execute the tool again automatically.
5. Persist known handler failures as `FAILED`; do not retry them automatically. Reconciliation is required before a retry decision.
6. Provide optional `ToolExecutionContext` to tools through an explicit `context_handler`; existing handler signatures remain compatible.
7. Offer in-memory and SQLite ledger implementations. Cross-process recovery requires the SQLite implementation to be configured with the same database path on every Agent instance.

## Consequences

- A completed tool result can be replayed after process restart without repeating the local handler.
- A crash during tool execution is surfaced as an ambiguous outcome, avoiding unsafe blind retries.
- External exactly-once behavior is not guaranteed. Side-effecting tools must pass the supplied idempotency key to an external API that supports idempotency, or query/reconcile the external operation before resolving the ledger.
- SQLite Ledger and Checkpoint Store currently use separate transactions, even if they share one database file. External side effects are outside both transactions.
- Worker leases, distributed run ownership, concurrent resume protection, and automated reconciliation remain out of scope.

## Acceptance

- Stable key reuse for the same run/tool-call pair and distinct keys for distinct calls.
- SQLite ledger survives store recreation.
- SUCCEEDED records replay their stored result without invoking the handler again.
- RUNNING records raise an explicit unknown-outcome error and leave the Agent checkpoint RUNNING.
- pytest and Ruff pass in CI.
