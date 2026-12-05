# Phase 8.7 · Durable Run Intervention

SQLiteRunQueue stores operator requests and decisions in the same database
as the queue. Queue eligibility and operator decisions use the same write
transactions. Use an intervention-enabled async dispatcher for every worker
that consumes the queue if active runs must honor pause requests.

## Operator workflow

```powershell
python -m examples.durable_async_worker worker --enable-interventions
python -m examples.durable_async_worker intervention pause run-123 review-1 --actor operator --reason review
python -m examples.durable_async_worker status run-123
python -m examples.durable_async_worker intervention approve run-123 review-1 --actor reviewer
python -m examples.durable_async_worker intervention history run-123
```

All commands can use the same `--db` argument before the subcommand.
For in-process hosts, construct `AsyncRunDispatcher` with
`enable_interventions=True`. With `SQLiteRunQueue`, operators can call
`request_pause`, `request_recovery`, `active_intervention`,
`decide_intervention`, and `intervention_history`. Read `queue.load` to
inspect the queue task and its current claim.

A queued run with an active pause is excluded from claims. A claimed run
observes the pause at its next safe boundary, after any in-flight response
or completed tool effect has been checkpointed. The dispatcher yields the
claim without consuming a retry and emits `dispatch.intervention_paused`.
Approval can proceed after it yields the claim or the queue lease expires.
If the run reaches a terminal queue state first, its outstanding intervention
is recorded as superseded. Rejection of a paused run moves it to the dead
letter queue.

Use `intervention recover` with a new request ID to request a redrive of a
dead letter. Approval requeues it with a fresh attempt allowance. The
checkpoint and tool ledger still govern resumption. A completed checkpoint
is reconciled, a runnable checkpoint is resumed, and failed checkpoints or
ambiguous tool outcomes still require review. Recovery preserves the fencing
token and its next claim advances the token.

Use stable request IDs for retries. Repeating the same request or decision
returns its recorded state. Conflicting IDs, a second active intervention,
and conflicting decisions raise `InterventionConflict`. Actor identities are
provided by the trusted local operator or authenticated embedding host.
CLI history prints audit metadata while the Python API also returns the
stored reason. A pause is cooperative and an in-flight provider call or tool
may finish before the worker observes it.
