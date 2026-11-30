# ADR-0030: Durable Async Agent Execution

- Status: Proposed
- Date: 2026-11-30
- Scope: Phase 5 · Durable Async Execution

## Context

The platform now has a native `AsyncAgent` and process-local admission/lifecycle controls. It also has a durable SQLite `RunQueue`, queue visibility leases, a synchronous `RunDispatcher`, `AgentWorker` leases with fencing tokens, and checkpoint/resume support.

These pieces are not yet composed into a native async durable worker. The current dispatcher and worker are synchronous. The async runtime example runs one in-process execution and demonstrates graceful drain, but it does not consume durable queued work or recover work after a process restart.

There is also an important consistency boundary: a lease check performed by a worker and a checkpoint write performed by a separate store are not one atomic operation. A worker that becomes stale near a checkpoint commit must not be allowed to overwrite progress owned by a newer worker. A simple callback check immediately before a save narrows the race but does not eliminate it.

## Goals

1. Dispatch durable queued Agent runs to native `AsyncAgent` instances without blocking the event loop on synchronous SQLite operations.
2. Preserve the existing queue and worker-lease contracts where possible; do not introduce a second unrelated queue.
3. Make lease renewal, loss detection, graceful worker shutdown, and process-crash recovery explicit.
4. Ensure a stale worker cannot commit a checkpoint after a newer fencing token has acquired ownership.
5. Keep at-least-once external side-effect semantics explicit and rely on the execution ledger, idempotency, and reconciliation rather than claiming exactly-once execution.
6. Preserve existing synchronous APIs and behavior.

## Proposed decisions

### 1. Reuse durable queue identity and semantics

- Reuse `RunQueue` / `SQLiteRunQueue` as the durable backlog for Agent runs.
- Reuse queue claim tokens for queue ownership and the existing worker lease concept for run-resume ownership; document why the two leases exist and their separate scopes.
- Do not treat `AsyncAdmissionController` as a durable queue. It remains a process-local concurrency gate.
- Do not merge Agent Run queue items with Task DAG tasks; they have different identities and lifecycle semantics.

### 2. Add a native async worker path

- Add an `AsyncAgentWorker` that awaits `AsyncAgent.resume` and maintains its run lease with an asyncio heartbeat task.
- Add an `AsyncRunDispatcher` that claims durable queue items, initializes or resumes the corresponding checkpoint, and completes/retries/dead-letters the queue item under the current queue claim.
- Keep model and tool I/O genuinely async. Do not wrap the synchronous Agent/dispatcher loop in `asyncio.to_thread()`.
- Existing synchronous SQLite queue/lease/checkpoint calls may be offloaded individually with `asyncio.to_thread()` until an async persistence contract is justified. Never hold a SQLite transaction open across an `await`.
- Worker shutdown stops new claims and drains active work; it does not silently cancel an active model/tool operation.

### 3. Fence durable checkpoint writes

A `run_guard` callback alone is insufficient because lease validation and checkpoint persistence can race.

- Define a fenced checkpoint persistence contract that binds a checkpoint commit to the current run lease owner and fencing token.
- Provide a SQLite implementation that validates lease ownership and writes the checkpoint in the same database transaction.
- A stale fencing token must fail the checkpoint commit, even if the stale worker resumes after a newer worker has taken over.
- Preserve the existing `CheckpointStore` API for non-leased and synchronous use cases. The fenced contract is an opt-in capability required by the durable async worker.
- Do not claim atomicity between SQLite and external model/tool side effects. A crash after an external side effect but before its ledger/checkpoint commit can still produce an unknown outcome.

### 4. Handle failure and recovery conservatively

- Queue lease expiry permits another dispatcher to reclaim work.
- Run lease expiry permits a new worker to resume the checkpoint with a higher fencing token.
- A lost lease prevents further durable checkpoint commits by the stale worker.
- Tool execution ledger states such as UNKNOWN / previously failed must continue to prevent blind replay; uncertain external effects require reconciliation.
- Retry only failures explicitly classified as safe/retryable. Unknown tool outcomes and permanent failures go to a reviewable dead-letter path.
- Queue and worker heartbeats must stop and join/cancel safely before releasing their latest lease snapshots.

### 5. Keep deployment scope honest

- SQLite remains a single-host / multi-process backend, not multi-host distributed coordination.
- The first Phase 5 implementation remains a modular monolith and does not add Redis, Kafka, RabbitMQ, FastAPI, Kubernetes, or a distributed database.
- Multiple processes on one host may compete through SQLite transactions and fencing. Multi-host deployment requires a future backend with equivalent atomic claim/fence semantics.
- External side effects remain at-least-once and require idempotency keys, downstream fencing, or reconciliation.

## Implementation sequence

1. **5.1 Fenced persistence:** define the lease-aware checkpoint protocol and implement an atomic SQLite checkpoint + lease store, with stale-owner race tests.
2. **5.2 Async worker:** implement `AsyncAgentWorker`, async heartbeat, lease-loss propagation, and safe shutdown.
3. **5.3 Async dispatcher:** compose `SQLiteRunQueue`, `AsyncAgentWorker`, and `AsyncAgent`; cover submit, claim, resume, completion, retry, and dead-letter semantics.
4. **5.4 Recovery and concurrency:** test competing workers, process-style lease expiry/takeover, stale checkpoint rejection, cancellation, and crash windows.
5. **5.5 Operations:** add a durable async worker example, startup/shutdown/recovery guide, and Phase 5 acceptance report.

Each implementation slice should be a small PR with deterministic tests and CI. The Phase 5 milestone acceptance remains a separate owner-reviewed PR.

## Non-goals

- Multi-host distributed scheduling.
- Exactly-once external side effects.
- Automatic compensation or saga orchestration.
- A generic workflow engine or replacement for Task Planning.
- Running arbitrary user code in-process with hard kill guarantees.
- Replacing the existing synchronous Agent worker path.

## Acceptance principles

- A newer fencing token always prevents an older worker from committing a checkpoint.
- Queue and run lease ownership are validated at every durable transition.
- Async model/tool I/O does not block the event loop.
- Worker shutdown stops ingress/claims before draining active work.
- Process restart and lease expiry recover queued work without inventing success.
- Unknown side-effect outcomes are not blindly retried.
- Existing synchronous tests and public APIs remain compatible.
- Tests and documentation explicitly state SQLite's single-host boundary and at-least-once delivery semantics.
