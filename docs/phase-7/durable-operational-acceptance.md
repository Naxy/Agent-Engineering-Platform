# Phase 7.5.3.5 · SQLite operational acceptance

The acceptance tests use a local workspace, one SQLite database, and separate Python processes. The database holds the coding run, operation journal, queue, and worker leases.

| Scenario | Verified behavior |
| --- | --- |
| Process exits after atomic patch replacement | The file contains the replacement, the patch journal remains `STARTED`, and the queue claim remains held until its lease expires. |
| Replacement dispatcher claims the expired task | It recovers the patch from the observed hash, preserves the proposal and approval snapshots, and persists the final report. Writes using the original run lease and queue claim are rejected. |
| A file changes before patch reconciliation | The replacement process preserves the external edit, marks the run `NEEDS_REVIEW`, and leaves the old patch operation `UNKNOWN`. Repeated dispatch exhausts the queue retry budget without replaying the patch. |
| Replacement process exits before acknowledging the queue | The report and terminal run state remain durable. A third process loads the existing report and completes the queue claim without applying the patch or creating another report. |
| Validation worker exits before persisting its result | A new owner preserves the unresolved operation and requires review when the host has no process-tree quiescence evidence. |
| Graceful shutdown overlaps a SQLite claim | Shutdown waits for the in-flight claim and its dispatch to finish. Calls after shutdown do not acquire further claims. |

The restart test uses a purpose-built handler to persist the report. The production dispatcher only acknowledges a queue item when the store has a terminal run and a successful `FINAL_REPORT` operation. If either record is missing after the handler returns, the queue uses its configured retry and dead-letter policy. On reclaim after both records were committed, the dispatcher loads the persisted report and acknowledges the queue claim without calling the handler.

The [durable Coding Agent integration](durable-coding-handler.md) also exercises
the production handler from approved admission through queue completion. Its
process-loss tests verify that completed tasks and committed patch candidates
survive restart, ambiguous validation requires review, and a persisted final
report survives interruption before the run's terminal transition.

The cross-process scenarios were exercised on Windows with local SQLite and a local filesystem. The validation host still supplies process-tree quiescence evidence. See [Validation Runner](validation-runner.md) for the recovery policy.

```powershell
python -m pytest -q tests/test_coding_run_operational.py tests/test_coding_run_handler.py tests/test_coding_run_validation_executor.py
```
