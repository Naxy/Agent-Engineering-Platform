from __future__ import annotations

import sqlite3

import pytest

from agent_engineering.evaluation import (
    CaseEvaluation,
    EvaluationCase,
    EvaluationCheck,
    EvaluationReport,
)
from agent_engineering.evaluation_store import (
    EvaluationDataset,
    EvaluationStoreConflict,
    SQLiteEvaluationStore,
)


def sample_dataset(version: int = 0) -> EvaluationDataset:
    return EvaluationDataset(
        dataset_id="support-regression",
        name="Support regression",
        cases=(
            EvaluationCase(
                case_id="greeting",
                input="Say hello",
                required_phrases=("hello",),
                max_turns=2,
            ),
            EvaluationCase(
                case_id="refund",
                input="Explain the refund policy",
                forbidden_phrases=("guaranteed refund",),
            ),
        ),
        version=version,
    )


def sample_report() -> EvaluationReport:
    return EvaluationReport(
        results=(
            CaseEvaluation(
                case_id="greeting",
                run_id="run-1",
                checks=(EvaluationCheck("llm_judge", True, "accurate", score=0.92),),
            ),
            CaseEvaluation(
                case_id="refund",
                run_id=None,
                checks=(),
                error_type="TimeoutError",
            ),
        )
    )


def test_dataset_normalizes_cases_and_rejects_duplicate_ids() -> None:
    case = EvaluationCase(case_id="one", input="hello", required_phrases=("hello",))
    dataset = EvaluationDataset("dataset", "Dataset", [case])

    assert dataset.cases == (case,)

    with pytest.raises(ValueError, match="unique"):
        EvaluationDataset("dataset", "Dataset", (case, case))


@pytest.mark.parametrize(
    ("dataset_id", "name", "cases", "version", "message"),
    [
        (" ", "name", (), 0, "dataset_id"),
        ("id", " ", (), 0, "name"),
        ("id", "name", (), 0, "at least one"),
        ("id", "name", ("not a case",), 0, "EvaluationCase"),
        ("id", "name", (EvaluationCase("x", "input"),), -1, "version"),
        ("id", "name", (EvaluationCase("x", "input"),), True, "version"),
    ],
)
def test_dataset_validates_fields(dataset_id, name, cases, version, message) -> None:
    with pytest.raises(ValueError, match=message):
        EvaluationDataset(dataset_id, name, cases, version)


def test_sqlite_store_persists_dataset_versions_and_rejects_stale_writes(tmp_path) -> None:
    database = tmp_path / "evaluation.db"
    store = SQLiteEvaluationStore(database)

    first = store.save_dataset(sample_dataset())
    assert first.version == 1
    assert store.load_dataset(first.dataset_id) == first
    assert store.load_dataset(first.dataset_id, version=1) == first

    changed = EvaluationDataset(
        dataset_id=first.dataset_id,
        name="Support regression v2",
        cases=(
            EvaluationCase(
                case_id="greeting",
                input="Say hello politely",
                required_phrases=("hello",),
            ),
        ),
        version=first.version,
    )
    second = store.save_dataset(changed, expected_version=1)

    assert second.version == 2
    assert store.load_dataset(first.dataset_id) == second
    assert store.load_dataset(first.dataset_id, version=1) == first
    assert store.load_dataset(first.dataset_id, version=2) == second

    with pytest.raises(EvaluationStoreConflict, match="stale dataset"):
        store.save_dataset(changed, expected_version=1)


def test_sqlite_store_persists_reports_and_links_them_to_dataset_versions(tmp_path) -> None:
    database = tmp_path / "evaluation.db"
    store = SQLiteEvaluationStore(database)
    dataset = store.save_dataset(sample_dataset())
    report = sample_report()

    saved = store.save_report(dataset.dataset_id, dataset.version, report)

    assert saved.dataset_id == dataset.dataset_id
    assert saved.dataset_version == dataset.version
    assert saved.report == report
    assert saved.report.results[0].checks[0].score == 0.92
    assert saved.created_at.endswith("+00:00")

    reopened = SQLiteEvaluationStore(database)
    assert reopened.load_report(saved.evaluation_id) == saved
    assert reopened.list_reports(dataset.dataset_id) == (saved,)


def test_report_must_reference_an_existing_dataset_version(tmp_path) -> None:
    store = SQLiteEvaluationStore(tmp_path / "evaluation.db")

    with pytest.raises(sqlite3.IntegrityError):
        store.save_report("missing", 1, sample_report())


def test_reports_are_listed_newest_first_and_keep_dataset_version(tmp_path) -> None:
    store = SQLiteEvaluationStore(tmp_path / "evaluation.db")
    dataset_v1 = store.save_dataset(sample_dataset())
    first = store.save_report(dataset_v1.dataset_id, 1, sample_report())

    dataset_v2 = store.save_dataset(
        EvaluationDataset(
            dataset_id=dataset_v1.dataset_id,
            name="Support regression v2",
            cases=(EvaluationCase("new-case", "new input", required_phrases=("new",)),),
            version=1,
        )
    )
    second = store.save_report(dataset_v2.dataset_id, 2, sample_report())

    records = store.list_reports(dataset_v1.dataset_id)
    assert {record.evaluation_id for record in records} == {
        first.evaluation_id,
        second.evaluation_id,
    }
    assert {record.dataset_version for record in records} == {1, 2}
    assert records[0].created_at >= records[1].created_at


def test_save_report_validates_report_and_dataset_version(tmp_path) -> None:
    store = SQLiteEvaluationStore(tmp_path / "evaluation.db")
    dataset = store.save_dataset(sample_dataset())

    with pytest.raises(TypeError, match="EvaluationReport"):
        store.save_report(dataset.dataset_id, 1, "not a report")

    with pytest.raises(ValueError, match="positive integer"):
        store.save_report(dataset.dataset_id, 0, sample_report())
