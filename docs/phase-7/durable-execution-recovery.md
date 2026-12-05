# Phase 7.5.3 · Durable Coding Execution and Recovery

**Status:** Proposed design — requires project-owner review before implementation.

## 1. Goal

Make the Phase 7.5 Coding Agent resumable across graceful shutdown and abrupt process loss without rebuilding the platform's durable runtime.

The current `CodingAgentOrchestrator` is deliberately synchronous and in-process. It returns a useful report, but its proposal, approval snapshot, per-task progress, generated patches, applied-patch evidence, and validation results are not durably coordinated as one coding run.

The target is not exactly-once execution. The target is **recoverable, fenced, evidence-backed at-least-once orchestration**, with ambiguous side effects surfaced for reconciliation rather than blindly replayed.

## 2. Existing foundations to reuse

Do not introduce a second general-purpose queue, worker lease system, or task scheduler.

| Existing component | Responsibility in 7.5.3 |
|---|---|
| `RunQueue` / `SQLiteRunQueue` | Durable run admission, queue claim, retry budget, dead-letter state |
| `AsyncRunDispatcher` | Durable dispatch loop and queue-lease heartbeat |
| `AsyncAgentWorker` / `WorkerLeaseStore` | Exclusive run ownership and fencing token |
| `SQLiteFencedCheckpointStore` | Reference implementation for atomic lease-fenced persistence |
| `TaskPlanStore` / `TaskExecutionEngine` | Durable plan/task state and task-level leases |
| `ExecutionLedger` | Existing unknown-outcome semantics for Agent tool calls |
| `ScopedPatchApplier` / `ValidationRunner` | Continue enforcing workspace, approval, and named-profile boundaries |

The Coding Agent should be a domain workflow composed on top of these primitives, not another runtime.

## 3. Proposed composition

```text
Host / UI
  | submit request
  v
RunQueue (stable run_id)
  |
  v
CodingRunDispatcher
  | queue claim + heartbeat
  v
CodingRunWorker
  | run lease + fencing token
  +-------------------------------+
  |                               |
  v                               v
CodingRunStore                 TaskExecutionEngine
  |                               |
  | proposal + approval           | task leases / DAG state
  | workflow journal              |
  | patch + validation evidence   |
  +---------------+---------------+
                  |
                  v
       CodingAgentOrchestrator
         |        |         |
         v        v         v
      Planner  Patch Gen  Validation
                  |
                  v
          ScopedPatchApplier
```

The diagram is logical. The implementation must preserve the existing component boundaries and avoid holding SQLite transactions open across provider calls, process execution, or other long-running work.

## 4. Durable run record and state machine

Introduce a coding-specific persistence contract only for state the existing stores do not own.

A durable coding run must bind:

- stable `run_id` and repository identity;
- the original request and bounded repository context (subject to host retention policy);
- serialized `CodingPlanProposal` and its fingerprint;
- the exact immutable `PlanApproval` snapshot and approval timestamp/actor metadata;
- current workflow phase and optimistic record version;
- task/operation progress references;
- durable patch-generation output and patch application evidence;
- validation profile identity, attempt, result status, exit code, duration, and bounded sanitized output;
- final `CodingRunReport` or a structured incomplete/reconciliation state.

The store must reject conflicting reuse of a `run_id`, stale versions, invalid state transitions, proposal/approval fingerprint mismatches, and writes from stale run-lease fencing tokens.

### State model

```text
QUEUED
  -> PREPARING
  -> AWAITING_APPROVAL
  -> APPROVED
  -> EXECUTING
  -> VALIDATING
  -> SUCCEEDED

Any active state may transition to:
  FAILED          (known terminal failure)
  INTERRUPTED     (work stopped; recovery required)
  NEEDS_REVIEW    (side-effect outcome cannot be established safely)

AWAITING_APPROVAL may transition to REJECTED.
```

A resumed run must load its persisted state and continue from the last **committed safe boundary**. It must never infer success from a missing exception or from queue completion alone.

Approval is a durable authorization boundary: recovery must use the exact stored approval snapshot. It must not regenerate approval, widen scopes, or silently accept a changed plan. A changed plan or expanded permission requires a new approval.

## 5. Operation journal and crash windows

Every externally meaningful coding operation receives a stable operation ID derived from `run_id`, task ID, operation kind, and sequence number. Persist intent before starting the operation and persist its observed result after completion.

| Operation | Recovery rule |
|---|---|
| Plan generation | If no proposal was committed, it may be regenerated; persist the accepted proposal before awaiting approval |
| Approval | Never synthesize or replay human approval; require the exact persisted approval record |
| LLM patch generation | Persist the complete validated candidate patch set before any file mutation; if the provider call was interrupted before output commit, a new generation attempt is allowed and recorded |
| Patch application | Reconcile the target against both expected-content and replacement hashes before retry; if neither matches, transition to `NEEDS_REVIEW` |
| Validation process | Persist STARTED before spawn and a terminal result after exit; a crash while STARTED has unknown outcome and must not be blindly rerun unless the host profile explicitly declares safe retry semantics |
| Final report | Persist the final report before marking the queue item completed |

Durable dispatcher handlers persist the report as a successful `FINAL_REPORT`
journal operation and transition the run to `SUCCEEDED`, `FAILED`, or `REJECTED`
before returning. A queue reclaim that finds both records can acknowledge the
claim directly using the persisted report.

Patch application is not transactionally atomic with SQLite. The design must not claim exactly-once file writes. Reconciliation must distinguish: not applied (target still matches expected content), applied (target matches replacement content), and conflict/unknown (neither matches).

Validation commands are host-configured but may still have side effects. Their retry policy must be explicit and profile-owned, not inferred from command names.

## 6. Fencing and stale-worker safety

- Queue claims protect dispatch ownership; run leases protect one coding run; task leases protect one task. These are separate scopes and must not be conflated.
- Every durable run-state transition and operation-journal transition must validate the current run lease owner and fencing token in the same SQLite transaction as the write.
- Task transitions continue to use `TaskExecutionEngine` and its task lease/fencing semantics.
- The worker checks ownership at safe boundaries before provider calls, before validation spawn, before patch application, and before finalization.
- A callback-only lease check is insufficient for durable writes because it has a check-then-write race.
- The patch applier currently documents process-local locking and host-controlled concurrency. Before crash-recoverable mutation is claimed, implementation must define a host-side mutation gate that prevents an expired/stale worker from racing a new owner. If that cannot be made atomic with the local file replacement, the residual race must be explicit and the recovery protocol must fail closed.

No worker may continue after lease loss. A stale worker must not overwrite a newer worker's durable progress.

## 7. Shutdown and process recovery

Graceful shutdown:

1. stop accepting new coding runs;
2. stop new queue claims;
3. allow active operations to reach a safe boundary within the configured drain budget;
4. persist `INTERRUPTED` / resumable state when safe;
5. stop heartbeats and relinquish only the latest owned lease snapshots;
6. leave unclaimed queue items untouched.

Abrupt process loss:

1. queue and run leases expire;
2. a new worker claims the run with higher fencing tokens;
3. it loads the durable run record and task plan;
4. it reconciles any STARTED operation without a terminal result;
5. it resumes only from a committed safe boundary, otherwise enters `NEEDS_REVIEW` or dead-letter state;
6. it persists a final report before queue completion.

SQLite remains a single-host / multi-process coordination backend. Multi-host execution, network filesystems, distributed locks, and exactly-once external effects are out of scope.

## 8. Implementation slices

### 7.5.3.1 · Durable contracts and serialization
- Define versioned coding-run record, state enum, operation journal, and strict serialization.
- Add round-trip, schema/version rejection, and optimistic concurrency tests.
- No provider, filesystem, or process execution.

### 7.5.3.2 · SQLite coding-run store
- Implement atomic create/load/CAS transitions and run-lease-fenced writes.
- Reuse the existing `worker_leases` table contract and same SQLite database.
- Test stale owner rejection, fencing-token takeover, conflicting run IDs, and transaction rollback.

### 7.5.3.3 · Durable coding dispatcher and worker
- Compose the existing queue, worker lease, task execution engine, coding orchestrator, and run store.
- Persist proposal and approval snapshots; require explicit approval before any mutation.
- Resume from committed task/operation boundaries.
- Keep existing synchronous API compatible.

### 7.5.3.4 · Side-effect reconciliation
- Persist patch intent/results and reconcile target hashes after interruption.
- Persist validation STARTED/terminal records and enforce profile retry policy.
- Unknown outcomes fail closed into `NEEDS_REVIEW`; no blind replay.

### 7.5.3.5 · Crash and operational acceptance
- See the [SQLite operational acceptance report](durable-operational-acceptance.md) for verified scenarios and the [durable Coding Agent integration](durable-coding-handler.md) for the production entry point.
- Add deterministic process-level tests that terminate a worker at controlled crash points and start a replacement process.
- Verify stale fencing tokens cannot commit, patch application is reconciled, validation is not blindly repeated, and final reports survive restart.
- Exercise graceful shutdown and abrupt process-loss/reclaim using the real SQLite stores.
- Publish an operational acceptance report; do not claim crash recovery is verified from unit tests alone.

## 9. Acceptance criteria

1. Same `run_id` + same request is idempotent; conflicting request is rejected.
2. A run can be loaded and resumed after a process restart.
3. Exact plan fingerprint and approval snapshot are preserved across restart.
4. No patch is applied before explicit approval.
5. A stale run lease cannot commit coding-run state or operation-journal updates.
6. A patch crash window is reconciled by hashes; unknown content is never overwritten automatically.
7. A validation crash window is treated as unknown unless the profile explicitly allows safe retry.
8. Completed task work is not regenerated or reapplied during recovery.
9. Queue completion happens only after a durable final report is committed.
10. Abrupt process loss, lease expiry, takeover, and recovery are tested with separate processes.
11. SQLite single-host and at-least-once limits are documented; no exactly-once claim is made.

## 10. Open decisions for project-owner review

1. **Persistence shape:** approve a dedicated `CodingRunStore` for coding-specific envelope and operation journal, while reusing the existing RunQueue, WorkerLeaseStore, TaskExecutionEngine, and ExecutionLedger.
2. **Task-state ownership:** approve `TaskExecutionEngine` / `TaskPlanStore` as the source of truth for task status; CodingRunStore stores workflow and side-effect evidence, not a duplicate task status machine.
3. **Unknown validation outcomes:** approve fail-closed `NEEDS_REVIEW` by default; only host-declared retry-safe validation profiles may be retried automatically.
4. **File mutation fence:** approve a dedicated mutation-gate design as a prerequisite to crash-safe patch application; do not rely on callback-only lease checks.
5. **Operational gate:** require real graceful-shutdown and abrupt-process-loss/reclaim acceptance before calling Phase 7.5.3 operationally complete.
