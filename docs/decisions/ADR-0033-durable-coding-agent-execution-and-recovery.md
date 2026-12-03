# ADR-0033: Durable Coding Agent Execution and Recovery

- **Status:** Proposed — requires project-owner review
- **Date:** 2026-12-03
- **Scope:** Phase 7.5.3

## Context

Phase 7.5.1 introduced an in-process `CodingAgentOrchestrator`; Phase 7.5.2 added a provider-backed patch generator. The coding workflow still does not durably coordinate its proposal, approval, task progress, patch operations, validation outcomes, and final report.

The platform already has a durable run queue, queue and worker leases, fenced Agent checkpoints, task-level leases, a task execution store, and an execution ledger. A second queue or generic worker implementation would duplicate these foundations.

There is also a critical side-effect boundary: SQLite state and local filesystem writes or validation subprocesses cannot participate in one atomic transaction. A crash can occur after a file is replaced or a process is started but before its result is durably recorded.

## Proposed decision

Compose the Coding Agent on top of the existing durable runtime and add only a coding-specific run store / operation journal for state not represented by existing stores.

1. Reuse `RunQueue` / `SQLiteRunQueue` for run admission, retry budget, claims, and dead letters.
2. Reuse worker leases and fencing for run ownership; reuse `TaskExecutionEngine` / `TaskPlanStore` for task ownership and task status.
3. Add a versioned `CodingRunStore` for the coding workflow envelope, immutable proposal and approval snapshots, operation journal, patch evidence, validation evidence, and final report.
4. Fence every durable coding-run write with the current run lease owner and fencing token in the same SQLite transaction.
5. Persist operation intent before provider, filesystem, or subprocess side effects. Persist observed results after completion.
6. Reconcile interrupted patch operations using expected/replacement content hashes. If the target matches neither, fail closed for human review.
7. Treat validation operations interrupted after process start as unknown by default; only explicitly host-declared retry-safe profiles may be retried.
8. Require a mutation gate before claiming stale-worker-safe file writes. A callback-only lease check is not sufficient.
9. Preserve explicit human approval and bind recovery to the exact persisted plan fingerprint and approval snapshot.
10. Make no exactly-once claim. SQLite remains single-host / multi-process and external effects remain at-least-once or outcome-unknown.

## Consequences

### Positive
- Reuses established queue, lease, task, and checkpoint primitives.
- Makes coding-specific recovery evidence durable without duplicating the generic runtime.
- Makes crash windows explicit and testable.
- Preserves human approval and workspace boundaries across restart.

### Trade-offs
- Adds a coding-specific persistence contract and schema.
- Filesystem mutation and validation process execution cannot be made atomic with SQLite; reconciliation and conservative unknown states are required.
- Crash recovery cannot be called operationally verified until separate-process crash/reclaim exercises pass.
- The existing patch applier's process-local locking is insufficient by itself for stale-worker fencing; a mutation gate must be designed and tested.

## Alternatives considered

- **Reuse Agent checkpoints as the complete coding run record:** rejected because the current checkpoint schema models Agent messages/turns, not coding proposals, approvals, file mutation evidence, or validation process state.
- **Build a second queue and worker system:** rejected because it duplicates RunQueue, WorkerLeaseStore, and TaskExecutionEngine.
- **Claim exactly-once file writes and validation:** rejected because SQLite cannot atomically commit arbitrary filesystem or process side effects.
- **Blindly retry every interrupted operation:** rejected because validation commands may have side effects and file mutations may already have occurred.

## Review questions

The project owner must approve the persistence shape, task-state ownership, validation unknown-outcome policy, mutation-gate prerequisite, and operational acceptance gate before implementation begins.
