# ADR-0011: Automatic Task Lease Heartbeat

- Status: Proposed
- Date: 2026-11-28
- Scope: Phase 2 · Task Execution V1.2

## Context

Task Execution V1.1 requires callers to renew long-running task claims
manually. A synchronous executor can block the calling worker thread for an
extended period, making inline renewal impractical and allowing a valid task
lease to expire while work is still running.

## Decision

Add an optional-by-default background heartbeat to
`TaskExecutionEngine.execute_claim`.

1. Normal calls without an explicit `now` start a dedicated daemon thread
   while the synchronous executor runs.
2. The default renewal interval is one-third of `lease_seconds`. Applications
   may configure `heartbeat_interval`, which must be finite, positive, and
   shorter than the lease duration.
3. The heartbeat renews the current immutable lease snapshot and publishes the
   returned snapshot under a lock. The execution thread reads the latest
   snapshot after stopping and joining the heartbeat.
4. Heartbeat renewal failure or loss of ownership causes
   `execute_claim` to raise `TaskLeaseLost`; the returning worker must not
   persist COMPLETED or FAILED state.
5. The heartbeat is stopped and joined before result persistence and lease
   release. Release uses the latest known snapshot, never an earlier snapshot
   invalidated by renewal.
6. An explicit `now` opts into deterministic/manual-clock mode and disables
   background heartbeat. Applications may also set
   `automatic_heartbeat=False`.

## Consequences

Positive:
- Long-running synchronous executors no longer need to implement a manual
  renewal loop for the common execution path.
- Lease renewal is independent of the executor's blocking call.
- Latest lease snapshot handling prevents stale-snapshot release after renewal.
- Lease loss is surfaced rather than allowing the returning worker to commit
  a task result.

Trade-offs and limits:
- Python cannot safely force-stop an arbitrary blocked synchronous function.
  The executor may continue running after lease loss; its external side effects
  must be idempotent or reconcilable.
- A heartbeat thread adds one thread per active task execution.
- Process termination stops the heartbeat; normal lease expiry and takeover
  remain the crash-recovery mechanism.
- The Plan Store and Lease Store still do not share an atomic transaction.
  The narrow ownership-check / plan-write race is not solved by heartbeat.
- This does not add retry/backoff, cancellation, compensation, or exactly-once
  execution semantics.

## Alternatives considered

- Caller-managed renewal only: retained as a supported option, but too easy to
  omit for synchronous long-running tasks.
- Async executor conversion: rejected for this increment because it would
  change the public executor contract and require an async runtime design.
- Forcefully terminating executor threads: rejected because Python threads
  cannot be safely killed and doing so could leave external side effects in an
  unknown state.
