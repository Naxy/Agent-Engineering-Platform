# Evaluation System · V1.1 Persistence

## Goal

V1.1 makes deterministic evaluations repeatable and auditable across process
restarts. It adds versioned datasets and durable reports without coupling
evaluation execution to SQLite.

## Dataset model

`EvaluationDataset` groups one or more immutable `EvaluationCase` values under
a stable `dataset_id` and human-readable name. Case IDs must be unique within
the dataset. Saving a dataset creates a new immutable version; earlier versions
remain readable.

`SQLiteEvaluationStore.save_dataset` uses optimistic concurrency. The
returned dataset carries the committed version and should be used as the basis
for the next update:

~~~python
from agent_engineering import (
    EvaluationCase,
    EvaluationDataset,
    SQLiteEvaluationStore,
)

store = SQLiteEvaluationStore("evaluation.db")
dataset = EvaluationDataset(
    dataset_id="customer-support",
    name="Customer support regression",
    cases=(
        EvaluationCase(
            case_id="greeting",
            input="Say hello",
            required_phrases=("hello",),
            max_turns=2,
        ),
    ),
)
dataset = store.save_dataset(dataset)
~~~

To create a new version, build a new dataset with the same ID and the version
returned by the previous save. A stale version raises
`EvaluationStoreConflict`. Load the latest version with `load_dataset(id)`,
or a historical snapshot with `load_dataset(id, version=n)`.

## Persisting reports

The suite remains responsible only for executing and evaluating cases. The
application chooses when to persist the result:

~~~python
from agent_engineering import EvaluationSuite

report = EvaluationSuite().evaluate(dataset.cases, agent.run_with_result)
record = store.save_report(dataset.dataset_id, dataset.version, report)

print(record.evaluation_id, record.report.pass_rate)
for previous in store.list_reports(dataset.dataset_id):
    print(
        previous.created_at,
        previous.dataset_version,
        previous.report.pass_rate,
    )
~~~

Each `EvaluationRunRecord` contains a generated evaluation ID, dataset ID,
exact dataset version, UTC creation timestamp, and immutable report. The store
rejects reports that reference a dataset version that does not exist.
`load_report` retrieves one run; `list_reports` returns a dataset's runs in
newest-first order.

## Persistence semantics

- Dataset versions are append-only. Updating a dataset does not overwrite its
  earlier case definitions.
- Dataset writes use SQLite transactions and optimistic version checks.
- Reports are immutable snapshots linked to a specific dataset version.
- Report pass counts and pass rate remain derived from the stored per-case
  results rather than separately persisted aggregates.
- SQLite supports single-host, multi-process access; it is not a multi-host
  distributed database.
- Dataset and report writes are separate operations. The caller should persist
  a report only after the suite finishes. A process crash between evaluation
  and report persistence can leave an evaluation without a stored report.
- V1.1 does not store provider/model configuration, prompt versions, tool
  versions, environment fingerprints, or source-control revisions. Those are
  candidates for a later reproducibility metadata layer.

## Data handling and safety

The store persists evaluation inputs, expected outputs, phrase constraints,
run IDs, check messages, and exception type names. Do not put API keys,
credentials, personal data, or production secrets in evaluation cases. Protect
the SQLite file with appropriate filesystem permissions, encryption at rest,
backup, retention, and deletion policies. SQLite storage is not an access
control boundary.

Evaluation datasets are test specifications, not tool permissions. Running a
dataset against a live Agent can still invoke real tools and cause side effects.
Use mock tools, isolated credentials, and non-production data for CI.

## Not included

- LLM-as-a-Judge or semantic correctness scoring.
- Parallel execution, scheduling, retries, dashboards, or quality gates.
- Automatic capture of provider/model/prompt/tool/environment metadata.
- Cross-system transactions between Agent execution and report persistence.
- Multi-host distributed persistence.

## Acceptance criteria

- Dataset definitions validate non-empty IDs/names, non-empty cases, unique
  case IDs, and valid versions.
- Saving a dataset creates a new immutable version and rejects stale writes.
- Historical dataset versions survive store recreation.
- Reports persist and reload with all per-case checks and run failures.
- Reports are linked to an existing dataset version and can be listed by
  dataset in newest-first order.
