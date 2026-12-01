# Phase 5 · Durable Async Execution

**Status:** 5.1–5.5 implementation is merged into `main`. Local verification has covered editable installation, durable submission, status/dead-letter inspection, and a real Worker completing a run. Graceful-stop confirmation and an abrupt-process-loss recovery exercise remain manual acceptance items.

## Goal

Connect the native async runtime from Phase 4 to the durable execution foundations from Phases 1–2. The outcome is a worker path that can consume persisted Agent runs, resume them asynchronously, survive process restarts through lease expiry, and reject stale checkpoint writes.

This phase is about durable execution of Agent runs. It does not replace Task Planning or claim to be a multi-host distributed scheduler.

## Existing foundation

The current `main` branch already contains:

- `AsyncAgent` with native async provider/tool calls, checkpoint/resume, and process-local admission.
- `AsyncRuntimeLifecycle` with close-admission and drain-only shutdown.
- `SQLiteRunQueue` with durable pending/claimed/completed/dead states, attempts, delayed retry, visibility leases, and queue fencing tokens.
- `AgentWorker` and `SQLiteWorkerLeaseStore` with run leases, heartbeat, and fencing tokens for synchronous resume.
- `RunDispatcher` that composes the durable queue with the synchronous Agent worker.
- `CheckpointStore` implementations and an execution ledger for tool-call recovery.

The missing piece is a native async composition of these capabilities. The current async end-to-end example is an in-process runtime example, not a durable queue consumer.

## Workstreams

### 5.1 Fenced checkpoint persistence

`SQLiteFencedCheckpointStore.save_fenced` validates the run lease owner, fencing token, and expiry, then performs the optimistic checkpoint version check and write inside the same `BEGIN IMMEDIATE` transaction. Its `worker_leases` and `agent_checkpoints` tables must use the same SQLite database. The existing `SQLiteCheckpointStore` and synchronous Agent APIs remain unchanged.

Acceptance:

- A stale worker cannot overwrite a checkpoint after a newer fencing token takes ownership.
- Lease validation and checkpoint commit are atomic in the SQLite implementation.
- Existing CheckpointStore implementations and synchronous Agent behavior remain compatible.
- Crash-window and competing-owner tests are deterministic.

### 5.2 Native async worker

Add `AsyncAgentWorker` that awaits `AsyncAgent.resume`, owns a run lease, and renews it with an asyncio heartbeat. SQLite lease calls must not block the event loop; initially they may be individually offloaded to a thread. No transaction may span an `await`.

Acceptance:

- Heartbeat renewal continues during slow async model/tool calls.
- Lease loss is surfaced and stale checkpoint commits are rejected by the fenced store.
- Heartbeat cleanup and lease release are cancellation-safe.
- Worker shutdown does not silently cancel active work.

### 5.3 Durable async dispatcher

`AsyncRunDispatcher` uses the existing `RunQueue` contract. Queue operations are offloaded with `asyncio.to_thread`; an asyncio heartbeat renews the queue visibility lease while `AsyncAgentWorker` owns a separate run lease. The queue-claim guard is composed with the worker's run-lease guard and checked by `AsyncAgent` before state transitions. The dispatcher initializes or resumes checkpoints and finalizes queue state only while holding the current queue claim.

Acceptance:

- Submit, claim, complete, delayed retry, and dead-letter paths are covered.
- Expired queue claims can be reclaimed with a higher queue token.
- The dispatcher does not confuse process-local admission with durable backlog.
- Unknown tool outcomes are not automatically retried.

### 5.4 Recovery and concurrency

Prove behavior across competing worker instances and restart-like scenarios using SQLite stores and deterministic clocks/fault injection.

Acceptance:

- A worker takeover after lease expiry advances the fencing token.
- The previous worker cannot commit a checkpoint or queue transition.
- A completed checkpoint can be reconciled with a queue item after a crash between the two stores.
- External side-effect ambiguity remains explicit and is not represented as exactly-once.

### 5.5 Operational integration

The runnable example is `examples/durable_async_worker.py`; the operational guide is [Durable Async Operations](operations.md). It covers durable submission, worker polling, status/dead-letter inspection, graceful drain, and restart recovery.

Acceptance:

- The example uses the durable SQLite queue and native AsyncAgent path.
- Graceful shutdown stops new claims before draining active work.
- Recovery after process restart is documented; the manual crash/reclaim exercise remains pending final evidence.
- Logs and traces remain metadata-only.

## Architecture constraints

- Keep the existing modular-monolith structure.
- Reuse RunQueue; do not add another queue abstraction without a demonstrated gap.
- Keep Agent Run scheduling separate from Task DAG execution.
- SQLite is single-host / multi-process only, not multi-host distributed coordination.
- External side effects remain at-least-once; require idempotency keys, downstream fencing, or reconciliation.
- Preserve existing synchronous APIs and tests.
- No Redis, Kafka, RabbitMQ, FastAPI, Kubernetes, or distributed database in this phase.

## Sequence and delivery

See [ADR-0030: Durable Async Agent Execution](../decisions/ADR-0030-durable-async-execution.md) for the proposed architecture and trade-offs.

Implementation will proceed in small PRs: 5.1 fenced persistence, 5.2 async worker, 5.3 async dispatcher, 5.4 recovery/concurrency, and 5.5 operations. Each small PR will be tested and merged after CI passes. The Phase 5 acceptance PR will remain open for owner review and merge.
