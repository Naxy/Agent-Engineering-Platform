# Durable Coding Agent integration

Use the same Coding Agent planner, patch generator, scoped applier, and validation
registry for synchronous and durable execution. `CodingAgentOrchestrator.execute`
continues to provide the synchronous API. The durable entry point opens the
queue, coding-run journal, run leases, and task execution store in one local
SQLite database.

```python
from agent_engineering import create_sqlite_coding_dispatcher

dispatcher = create_sqlite_coding_dispatcher(
    "data/coding.sqlite",
    orchestrator,
    repository_id=request.repository_id,
    owner_id="coding-worker-1",
)
proposal = orchestrator.prepare(request)
# Obtain the explicit approval for this exact proposal through the host UI.
await dispatcher.submit_approved(run_id, proposal, approval)
outcome = await dispatcher.run_once()
```

Keep the database outside the agent's writable workspace and include it in
ordinary host retention controls. Committed patch candidates contain expected
and replacement source text. Validation output is stored in operation records
and the final report links to it by operation ID.

## Admission and restart

- `submit_approved` persists the exact proposal and approval under the run lease
  before publishing the run ID to the queue. If admission is interrupted, the
  host can repeat it with the same run ID and identical snapshots.
- `TaskExecutionEngine` uses the transactional task store for the run's task
  graph, claims, lifecycle, and results. Each run has its own task-plan identity
  even if it reuses an approved proposal. The coding-run store holds approval,
  stage, and operation evidence.
- Each task previews and journals all generated patches before applying any of
  them. Recovery handles an outstanding task before claiming newly ready work.
  It reuses committed candidates, skips confirmed file replacements, and
  reconciles interrupted replacements against the workspace hashes. A changed
  pre-image moves the run to `NEEDS_REVIEW`.
- Runs with side-effect journals created by a different host handler require
  reconciliation by that host before they can use this workflow.
- Validation reuses persisted results. An interrupted launch requires review
  unless the profile allows retry and the optional host `validation_quiesced`
  callback proves the prior process tree cannot still execute.
- Queue acknowledgement requires both a terminal run and a successful
  `FINAL_REPORT`. Recovery can finish the terminal transition from a committed
  report, or acknowledge directly when both records already exist.

Hosts can use `run_forever` and `shutdown` for a persistent polling loop. After a
restart, create another dispatcher with the same database and original workspace.
Queue retries and task lease expiry can occur at different times. Keep the queue
retry budget and delay sufficient for an outstanding task lease to expire.

## Verification

```powershell
python -m pytest -q tests/test_coding_run_handler.py tests/test_coding_run_operational.py
```
