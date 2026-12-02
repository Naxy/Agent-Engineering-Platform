# Phase 5 · Durable Async Operations

> **Status:** Operational CLI and Worker path are merged. Local smoke verification has covered installation, submission, status/dead-letter inspection, and a completed real Worker run. Graceful-stop confirmation and abrupt-crash recovery remain manual acceptance exercises. This guide describes the SQLite single-host worker path; it is not a multi-host deployment recipe.

## Local verification

Run the offline test and lint suite from the repository root:

~~~powershell
python -m pip install -e ".[dev,async-openai,otel]"
python -m pytest -vv
python -m ruff check .
~~~

The durable worker example itself uses a real model gateway; the automated suite should use deterministic fake providers and local SQLite files. Keep those two validation layers separate.

## What this delivers

The durable async path composes:

- SQLiteRunQueue for persisted pending/claimed/completed/dead work.
- SQLiteWorkerLeaseStore for run ownership and monotonically increasing fencing tokens.
- SQLiteFencedCheckpointStore for atomic lease validation and checkpoint commits.
- SQLiteExecutionLedger for tool execution evidence and unknown-outcome protection.
- AsyncAgentWorker for native async resume and run-lease heartbeat.
- AsyncRunDispatcher for queue claiming, queue-lease heartbeat, retry/dead-letter handling, and graceful drain.

All four SQLite stores must point at the **same database file**. The database is the durable boundary for this single-host design.

## Install and configure

From the repository root:

~~~powershell
python -m pip install -e ".[async-openai]"
Copy-Item .env.example .env
~~~

Set the model gateway variables in .env:

~~~dotenv
DASHSCOPE_API_KEY=your-api-key
DASHSCOPE_MODEL=your-model-name
DASHSCOPE_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
~~~

The example also accepts the generic LLM_* and OPENAI_* settings supported by the provider. Never commit .env or paste API keys into issue/PR comments.

## Submit a durable run

Submission is independent of the model provider and does not require a running worker:

~~~powershell
python examples/durable_async_worker.py submit "What is 23 multiplied by 19?" --run-id demo-001
~~~

The command persists a queue row and prints its run ID. Repeating the same run ID with the same payload is idempotent; using the same run ID with a different payload is rejected.

## Start a worker

~~~powershell
python examples/durable_async_worker.py worker --owner-id worker-a
~~~

The worker polls the SQLite queue, resumes claimed runs through AsyncAgentWorker, and logs metadata-only lifecycle events. Press Ctrl+C to stop accepting new claims and drain the active dispatch before closing the provider client.

Run a second worker in another terminal with a different owner ID to exercise competing claims:

~~~powershell
python examples/durable_async_worker.py worker --owner-id worker-b
~~~

The SQLite stores coordinate multiple processes on the same host. They do not provide multi-host coordination.

## Inspect state and dead letters

~~~powershell
python examples/durable_async_worker.py queue-summary
python examples/durable_async_worker.py status demo-001
python examples/durable_async_worker.py dead-letters --limit 20
~~~

The `queue-summary` command reports aggregate pending / claimed / completed / dead counts and oldest pending / claimed ages without loading or printing task payloads. `status` reports queue ownership, queue claim token, run-lease owner/fencing token, checkpoint status/version, turn count, tool-call count, attempts, and a sanitized last-error type. `dead-letters` is capped at 100 rows and reports run IDs, attempts, and sanitized error types only. Routine CLI inspection never prints prompt, conversation content, raw exception messages, or tool arguments/results.

A task can be:

- pending: ready now or waiting for its retry delay.
- claimed: currently owned, or awaiting lease expiry after a worker crash.
- completed: the queue item was reconciled with a completed checkpoint.
- dead: attempts were exhausted or the outcome requires manual review.

## Restart recovery exercise

1. Submit a run with a stable run ID.
2. Start a worker and wait until status reports claimed.
3. To simulate abrupt process loss, terminate the worker process without graceful shutdown while the model request is in flight. Do not delete the SQLite database.
4. Wait for both the queue visibility lease and run lease to expire. Their defaults are 30 seconds.
5. Start a new worker with a different owner ID.
6. The new worker reclaims the queue item, advances the queue claim token and run fencing token, then resumes the existing RUNNING checkpoint.
7. Inspect the run again. It should become completed, or dead if the execution ledger identifies an unknown external tool outcome that requires reconciliation.

A graceful Ctrl+C is **not** a crash test: it drains active work before exiting. An abrupt kill may interrupt a provider request or tool. If an external side effect may have happened but its success was not durably recorded, the platform must not blindly repeat it. Use downstream idempotency keys or manual reconciliation.

## Operational boundaries

- SQLite queue, worker leases, checkpoints, and execution ledger are single-host / multi-process foundations, not a distributed multi-host scheduler.
- Keep the database on a local filesystem with reliable SQLite locking; do not assume network filesystems provide safe coordination.
- Queue lease and run lease are distinct: one fences queue ownership; the other fences checkpoint writes.
- Fencing prevents stale workers from committing newer checkpoint state. It cannot undo an external side effect already accepted by another system.
- Shutdown stops future claims and drains active work; it does not forcibly cancel provider/tool operations.
- The current checkpoint and execution-ledger interfaces are synchronous and may briefly block the event loop during local SQLite operations.
- Configure backup, disk monitoring, retention, and database maintenance at the host-application level.
- Do not delete, replace, or concurrently migrate the database while workers are active.

## Suggested host shutdown order

1. Stop ingress or task submission.
2. Signal every dispatcher to stop claiming new work.
3. Await active dispatch drain.
4. Close provider clients and other external clients.
5. Flush telemetry independently.
6. Back up or rotate the SQLite database according to the host's retention policy.
