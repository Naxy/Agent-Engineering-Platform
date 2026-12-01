# Phase 5 · Durable Async Execution

**Status:** 5.1 fenced persistence, 5.2 async worker, and 5.3 async dispatcher are implemented. 5.4 recovery/concurrency is in final verification. 5.5 operational integration is in progress.

## Goal

Connect the native async runtime from Phase 4 to the durable execution foundations from Phases 1–2. The outcome is a worker path that can consume persisted Agent runs, survive process restarts through lease expiry, and reject stale checkpoint writes.

This phase is about durable execution of Agent runs. It does not replace Task Planning or claim to be a multi-host distributed scheduler.

## Existing foundation

The implementation composes:

- AsyncAgent with native async provider/tool calls, checkpoint/resume, and process-local admission.
- AsyncRuntimeLifecycle with close-admission and drain-only shutdown.
- SQLiteRunQueue with durable pending/claimed/completed/dead states, attempts, delayed retry, visibility leases, and queue fencing tokens.
- AsyncAgentWorker and SQLiteWorkerLeaseStore with run leases, heartbeat, and fencing tokens.
- AsyncRunDispatcher that composes the durable queue with the async Agent worker.
- SQLiteFencedCheckpointStore that atomically validates run-lease ownership and commits checkpoints.
- SQLiteExecutionLedger for durable tool execution evidence.

## Workstreams

### 5.1 Fenced checkpoint persistence — implemented

SQLiteFencedCheckpointStore.save_fenced validates the run lease owner, fencing token, and expiry, then performs the optimistic checkpoint version check and write inside the same BEGIN IMMEDIATE transaction. The worker lease and checkpoint tables must use the same SQLite database.

Initial RUNNING checkpoints are created once, before worker ownership begins. That initial insert is immutable; every subsequent state transition requires save_fenced under the current worker lease.

### 5.2 Native async worker — implemented

AsyncAgentWorker awaits AsyncAgent.resume, owns a run lease, and renews it with an asyncio heartbeat. SQLite lease operations are individually offloaded to a thread. No transaction spans an await.

### 5.3 Durable async dispatcher — implemented

AsyncRunDispatcher reuses RunQueue, claims durable queue items, initializes or resumes checkpoints, and finalizes queue state only while holding the current queue claim. Queue operations are offloaded with asyncio.to_thread; queue and run leases have separate ownership scopes.

### 5.4 Recovery and concurrency — final verification

Acceptance includes worker takeover after lease expiry, monotonically increasing fencing tokens, stale-worker rejection, reconciliation of completed checkpoints after a crash between queue and checkpoint updates, and explicit handling of unknown external tool outcomes. The final queue-lease-loss regression test is in the Phase 5.4 review branch.

### 5.5 Operational integration — in progress

The runnable example is examples/durable_async_worker.py; the operational guide is [Durable Async Operations](operations.md). They cover durable submission, worker polling, status/dead-letter inspection, graceful drain, and restart recovery.

Acceptance:
- The example uses the durable SQLite queue and native AsyncAgent path.
- Graceful shutdown stops new claims before draining active work.
- Recovery after process restart is demonstrated with deterministic local steps.
- Logs and traces remain metadata-only.

## Architecture constraints

- Keep the existing modular-monolith structure.
- Reuse RunQueue; do not add another queue abstraction without a demonstrated gap.
- Keep Agent Run scheduling separate from Task DAG execution.
- SQLite is single-host / multi-process only, not multi-host distributed coordination.
- External side effects remain at-least-once; require idempotency keys, downstream fencing, or reconciliation.
- Preserve existing synchronous APIs and tests.
- No Redis, Kafka, RabbitMQ, FastAPI, Kubernetes, or distributed database in this phase.

## Operational boundaries

- Admission is process-local and does not replace the durable queue.
- Queue lease and run lease are distinct and must both remain current.
- Shutdown is drain-only; it does not forcibly terminate in-flight provider/tool operations.
- Synchronous SQLite checkpoint and execution-ledger calls may briefly block the event loop.
- A stale worker cannot commit a fenced checkpoint, but an external side effect already accepted by a downstream service cannot be rolled back by the Agent runtime.

## Delivery

Implementation proceeds in small PRs. Small PRs are merged after their verification gates pass. The Phase 5 acceptance PR remains a milestone for owner review and merge.
