# ADR-0014: Versioned Evaluation Datasets and Reports

- Status: Proposed
- Date: 2026-11-28
- Scope: Phase 2 · Evaluation System V1.1

## Context

Evaluation System V1 can execute deterministic cases and return an immutable
in-memory report, but it cannot preserve dataset definitions or results across
process restarts. This prevents historical regression comparisons and makes
repeated evaluation runs difficult to audit.

## Decision

Add a provider-independent `EvaluationDataset` model and a persistence
contract implemented by `SQLiteEvaluationStore`.

1. A dataset has a stable ID, name, non-empty tuple of EvaluationCase values,
   and committed version.
2. Dataset versions are append-only. Saving uses optimistic concurrency and
   returns the newly committed version.
3. Historical dataset versions remain loadable by explicit version number.
4. Evaluation reports are stored as immutable snapshots linked to an existing
   dataset ID and exact dataset version.
5. Each persisted run receives a generated evaluation ID and UTC timestamp.
6. EvaluationSuite remains independent of persistence; applications explicitly
   save reports after evaluation.

## Consequences

Positive:
- Test definitions can be reused and reviewed as versioned artifacts.
- Historical reports remain associated with the exact dataset version.
- SQLite persistence survives process restarts and supports optimistic writes.
- Evaluation execution remains decoupled from storage and database concerns.

Trade-offs and limits:
- Dataset and report persistence are separate from Agent execution; a crash
  after evaluation but before report persistence can lose the report.
- SQLite provides single-host, multi-process coordination, not multi-host
  distributed storage.
- Provider/model, prompt, tool, and environment metadata are not captured.
- The store persists test inputs and report details; operators must protect
  the database and apply retention/deletion policies.
- No semantic judge, parallel execution, retry orchestration, dashboard, or
  production quality gate is introduced.

## Alternatives considered

- Store only the latest dataset: rejected because historical runs would lose
  their original case definitions.
- Couple SQLite writes directly into EvaluationSuite: rejected to keep suite
  execution provider- and storage-independent.
- Add a remote database immediately: rejected because the project is still a
  single-host learning platform and SQLite matches the existing persistence
  baseline.
