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

## Review handoff

Retrieve a terminal report with `await dispatcher.load_report(run_id)`, including
after restart. The report lists task outcomes, changed paths, failure details,
and validation evidence. Each validation entry links to its operation record
by ID. A terminal report can describe a failed run with some changes applied.

New reports include a `review` section. It takes the rationale from the approved
task descriptions and reconstructs text diffs from committed patch candidates
and confirmed application records. Entries are in application order, so a file
edited by multiple tasks can appear more than once. Later workspace changes do
not change the report. A run awaiting review with no committed final report
returns `None`; its run state and operation journal remain available to the host.

The report includes up to 32 KiB of UTF-8 diff text. It includes a whole diff or
marks it omitted, preserving the operation ID, task, path, and outcome either
way. The pre-image used by the text diff may have normalized line endings.
`normalized_pre_image` identifies when its hash differs from the recorded
original bytes. If the report is close to the journal's record-size limit, it
can omit the whole review section and record that reason. Older completed
reports remain readable in their original format.

Review diffs can contain approved source text. Handle them under the same
retention and access controls as the operation journal. Commit, push, PR
operations, releases, and deployment remain separate host operations.

## Verification

```powershell
python -m pytest -q tests/test_coding_run_handler.py tests/test_coding_run_operational.py
```
