# ADR-0005: Persistent Run Queue and Dispatcher

- Status: Accepted for Phase 1 implementation
- Date: 2026-11-24

## Context

The Agent can persist and resume a run, and AgentWorker can hold a run lease, but there is no durable submission or scheduling boundary. Callers still need to create checkpoints and invoke workers themselves. A queue is needed to decouple task submission from execution and to recover work after a dispatcher process exits.

## Decision

1. Introduce a provider-neutral `RunQueue` protocol and SQLite/InMemory implementations.
2. Persist run_id, user_input, task status, attempts, max_attempts, available_at, claim owner, lease expiry, fencing token, timestamps, and last error.
3. Make submit idempotent by run_id and payload: repeated identical submissions return the existing task; a different payload for the same run_id raises `RunQueueConflict`.
4. Claim tasks atomically with SQLite `BEGIN IMMEDIATE`. Claims have expiring visibility leases and monotonically increasing fencing tokens.
5. Heartbeat queue claims while Agent execution is in progress. Queue claim ownership and Agent Worker Run Lease remain separate protections, each with its own heartbeat.
6. Add `Agent.initialize_run()` to persist an initial RUNNING checkpoint for a queue-submitted run. Dispatcher checks existing checkpoints before initializing or resuming.
7. Add a synchronous `RunDispatcher` with submit, run_once, run_forever, and graceful shutdown. Shutdown stops new claims but does not interrupt an in-flight synchronous call.
8. Retry only temporary Worker lease conflicts/losses. Provider/tool failures and ambiguous tool outcomes go to the Dead Letter Queue rather than being blindly replayed.
9. If a task is reclaimed after process failure, Dispatcher resumes a RUNNING checkpoint or repairs the queue status from an already COMPLETED checkpoint. FAILED checkpoints are sent to DLQ.
10. Expose DLQ inspection; do not provide automatic redrive in V1.

## Consequences

- SQLite queue, checkpoint, execution ledger, and worker lease stores can share one supported local database file for single-host, multi-process experiments.
- Queue payloads contain raw user_input. Deployments must define encryption, access control, retention, and deletion policies before storing sensitive business data.
- Queue visibility leases and Worker Run Leases are independently heartbeated. The Agent receives a cooperative guard that checks both ownerships at safe execution boundaries.
- A process crash leaves a claimed task reclaimable after lease expiry. The next Dispatcher inspects the checkpoint to decide whether to initialize, resume, complete, or dead-letter.
- The retry budget counts queue claims. Repeated crashes can exhaust the budget and move a task to DLQ.
- A DLQ item may have an Agent checkpoint or Tool Execution Ledger record that requires reconciliation. It must not be blindly re-submitted.
- SQLite is not a multi-host coordination or high-availability service. Do not rely on unverified network filesystem locking semantics.
- V1 is a synchronous single-task dispatcher. Priority scheduling, fair scheduling, concurrent async workers, automatic DLQ redrive, admin APIs, and distributed queue backends are deferred.

## Acceptance

- Duplicate submission with same run_id and payload is idempotent; conflicting payload is rejected.
- Concurrent SQLite claimers produce one winner for one ready task.
- Claims can be renewed; expired claims can be reclaimed with a higher fencing token.
- Stale claim owners cannot complete or mutate a task after takeover.
- Retry delay and max-attempt budget are enforced; exhausted tasks appear in DLQ.
- Dispatcher creates an initial checkpoint, executes through AgentWorker, and marks the queue task completed.
- Dispatcher recovers from an already-completed checkpoint without calling the Provider again.
- Temporary Worker lease conflicts are requeued; Agent/provider/tool failures are sent to DLQ.
- Long-running Agent execution retains the queue claim through heartbeat.
- Graceful shutdown prevents new claims and leaves pending work untouched.
- pytest and Ruff pass in CI.
