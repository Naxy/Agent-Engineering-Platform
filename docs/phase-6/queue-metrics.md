# Phase 6.2 · Queue Metrics and Bounded Inspection

## Queue summary contract

RunQueue.summarize(now=...) returns an immutable QueueSummary containing:

- task counts for pending, claimed, completed, and dead
- age of the oldest pending and claimed task, measured from task creation
- the observation timestamp and a derived total

The summary contains no run IDs, worker IDs, queue payloads, raw errors, or lease tokens.

InMemoryRunQueue computes the snapshot from its in-memory tasks. SQLiteRunQueue maintains a singleton aggregate row using SQLite triggers in the same transaction as queue inserts and status transitions. Existing databases are initialized from their current queue rows when the aggregate table is first created. Counts are constant-size reads after migration. Oldest-task ages use indexed MIN(created_at) lookups; task payload rows are not hydrated.

## Metrics

record_queue_summary(queue, recorder, now=...) reuses the existing MetricsRecorder abstraction:

| Metric | Kind | Labels |
|---|---|---|
| queue.tasks | observation | status = pending / claimed / completed / dead |
| queue.oldest_pending_age_seconds | observation | none |
| queue.oldest_claimed_age_seconds | observation | none |
| queue.wait_duration_seconds | observation | none (first claim only) |
| dispatcher.events | counter | event_type |
| dispatcher.duration_ms | observation | optional status |

Queue counts are snapshot observations, not monotonic counters. Dispatcher event counters are monotonic increments at the recorder boundary. Recorder exceptions are isolated by record_metric; telemetry never changes queue ownership or task execution.

The host decides when to sample queue summaries. The core does not start background polling or introduce a metrics exporter.

## Cardinality and privacy

Metric labels use the existing allowlist. Status and event type are bounded values. Run IDs, worker IDs, dispatcher IDs, lease/fencing tokens, exception messages, and business payloads are never labels or metric values.

## Cost and limitations

SQLite status counts are maintained transactionally, avoiding repeated full queue aggregation scans. Oldest ages require indexed lookups by status and creation time. The in-memory implementation is intended for tests and small local workloads and scans its current task set.

This remains a single-host SQLite queue, not a distributed scheduler. Aggregate counts are operational signals, not an audit log or source of truth; task rows, checkpoints, leases, and execution ledger remain authoritative.
