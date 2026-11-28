# ADR-0012: Transactional Task Execution Store

- Status: Proposed
- Date: 2026-11-28
- Scope: Phase 2 · Task Execution V1.3

## Context

Task Execution V1.1/V1.2 stores task plans and leases behind separate
TaskPlanStore and TaskLeaseStore contracts. The engine checks lease ownership
before mutating a plan, but the ownership check and plan write are separate
operations. A lease can be taken over between those operations, allowing a
stale worker to race with result persistence.

Claiming also spans two independent writes: acquire a lease, then persist the
task as RUNNING. A process crash between them can leave a lease without a
matching RUNNING transition until expiry.

## Decision

Add SQLiteTaskExecutionStore as a unified implementation of plan and lease
persistence. Applications pass the same instance as both plan_store and
lease_store.

1. Task claim runs under BEGIN IMMEDIATE. The store verifies plan/task state,
   checks lease expiry, increments the fencing token, transitions the task to
   RUNNING, and persists the plan and lease in one transaction.
2. Task finalization runs under BEGIN IMMEDIATE. The store verifies owner ID,
   fencing token, exact lease snapshot, and expiry; transitions the RUNNING
   task to COMPLETED or FAILED; increments the plan version; and deletes the
   lease in one transaction.
3. TaskExecutionEngine detects the unified store capability and uses atomic
   claim/finalize operations. Existing separate stores remain supported for
   compatibility.
4. The store uses the existing task_plans and task_leases SQLite table shapes,
   allowing the unified store to share a database file with existing SQLite
   plan/lease store instances.

## Consequences

Positive:
- Atomic claim prevents a crash between lease acquisition and RUNNING state
  persistence.
- Atomic finalization prevents a stale owner from committing a result after
  lease takeover.
- Plan version changes and lease transitions commit or roll back together.
- No new third-party dependencies are required.

Trade-offs and limits:
- Atomicity is guaranteed only when the same SQLiteTaskExecutionStore instance
  is supplied for both store roles. Separate stores retain the old race.
- SQLite is still single-host / multi-process coordination, not a multi-host
  distributed database.
- External side effects cannot participate in the local SQLite transaction.
  A crash after an external action but before finalization leaves the task
  eligible for takeover and replay. Delivery remains at-least-once.
- Stable idempotency keys and/or downstream reconciliation remain mandatory.
  Fencing tokens protect external systems only when those systems validate
  them.
- This does not add retry policy, cancellation, compensation, or exactly-once
  execution.

## Alternatives considered

- Keep the split stores and add another ownership check: rejected because a
  check immediately before a write still leaves a check-then-write race.
- Replace the existing store protocols entirely: rejected to preserve the
  current in-memory and SQLite implementations and avoid a breaking API
  change.
- Claim exactly-once execution: rejected because a local transaction cannot
  atomically commit arbitrary external side effects.
