# ADR-0004: Worker Lease and Cooperative Run Ownership

- Status: Accepted for Phase 1 implementation
- Date: 2026-11-24

## Context

Checkpoint optimistic concurrency and the Tool Execution Ledger reduce duplicate state writes and tool execution, but multiple workers can still attempt to resume the same run concurrently. A worker needs an atomic ownership claim, lease renewal, and a safe takeover path after process failure.

## Decision

1. Define a `WorkerLeaseStore` protocol with acquire, renew, release, and load operations.
2. Represent a lease with run_id, owner_id, expiry timestamp, and a monotonically increasing fencing token.
3. Implement in-memory and SQLite stores. SQLite acquisition and renewal use `BEGIN IMMEDIATE` and conditional updates.
4. A live lease cannot be acquired by another owner. An expired/released lease may be acquired by a new owner, incrementing the fencing token.
5. `AgentWorker.resume()` acquires a lease, heartbeats in a background thread, passes a cooperative run guard into `Agent.resume()`, and releases the lease on exit.
6. Agent checks the run guard before model requests, tool calls, and checkpoint writes. A rejected guard leaves the run recoverable rather than marking it FAILED.
7. Keep Checkpoint optimistic versioning and Tool Execution Ledger as separate protections.

## Consequences

- Multiple processes sharing the same SQLite database file can coordinate exclusive run claims.
- Expired leases can be taken over; an old owner cannot renew or release a newer owner's lease.
- The fencing token is exposed for downstream enforcement, but Checkpoint Store and external systems do not yet validate it. This is not a complete end-to-end fencing implementation.
- Synchronous model/tool calls cannot be forcibly interrupted. If a lease is lost during a call, the Agent stops at the next guard boundary; the in-flight call may still incur cost or perform an external side effect.
- SQLite is not a multi-host coordination service. Do not assume safe semantics on network filesystems without verified locking behavior.
- External side-effecting tools must still honor idempotency keys and provide reconciliation.

## Acceptance

- Competing owners cannot acquire an unexpired lease.
- Lease renewal requires the current owner and fencing token.
- Expired/released lease takeover increments the fencing token.
- SQLite lease state survives store recreation.
- AgentWorker heartbeats during a long resume and releases the lease afterward.
- Lease loss reaches Agent's cooperative guard and raises a dedicated error.
- pytest and Ruff pass in CI.
