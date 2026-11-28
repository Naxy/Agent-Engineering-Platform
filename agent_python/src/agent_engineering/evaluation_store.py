"""Versioned evaluation datasets and durable evaluation report storage."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any, Protocol
from uuid import uuid4

from agent_engineering.evaluation import (
    CaseEvaluation,
    EvaluationCase,
    EvaluationCheck,
    EvaluationReport,
)


@dataclass(frozen=True, slots=True)
class EvaluationDataset:
    """An immutable, versioned collection of evaluation cases."""

    dataset_id: str
    name: str
    cases: tuple[EvaluationCase, ...]
    version: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.dataset_id, str) or not self.dataset_id.strip():
            raise ValueError("dataset_id must be a non-empty string")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("name must be a non-empty string")
        cases = tuple(self.cases)
        if not cases:
            raise ValueError("a dataset must contain at least one case")
        if any(not isinstance(case, EvaluationCase) for case in cases):
            raise ValueError("cases must contain EvaluationCase instances")
        case_ids = [case.case_id for case in cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("evaluation case IDs must be unique within a dataset")
        if (
            not isinstance(self.version, int)
            or isinstance(self.version, bool)
            or self.version < 0
        ):
            raise ValueError("version must be a non-negative integer")
        object.__setattr__(self, "cases", cases)


@dataclass(frozen=True, slots=True)
class EvaluationRunRecord:
    """A persisted report linked to the exact dataset version it evaluated."""

    evaluation_id: str
    dataset_id: str
    dataset_version: int
    created_at: str
    report: EvaluationReport


class EvaluationStoreConflict(RuntimeError):
    """Raised when a dataset update is based on a stale version."""


class EvaluationStore(Protocol):
    """Persistence contract for versioned datasets and evaluation reports."""

    def save_dataset(
        self, dataset: EvaluationDataset, *, expected_version: int | None = None
    ) -> EvaluationDataset:
        """Append a dataset version using optimistic concurrency."""

    def load_dataset(
        self, dataset_id: str, *, version: int | None = None
    ) -> EvaluationDataset | None:
        """Load the latest dataset version or a specific historical version."""

    def save_report(
        self, dataset_id: str, dataset_version: int, report: EvaluationReport
    ) -> EvaluationRunRecord:
        """Persist a report against an existing dataset version."""

    def load_report(self, evaluation_id: str) -> EvaluationRunRecord | None:
        """Load one persisted evaluation run."""

    def list_reports(self, dataset_id: str) -> tuple[EvaluationRunRecord, ...]:
        """List reports for a dataset, newest first."""


class SQLiteEvaluationStore:
    """SQLite persistence for immutable dataset versions and evaluation reports.

    SQLite provides single-host, multi-process coordination. It is not a
    multi-host distributed datastore.
    """

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        self._lock = RLock()
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS evaluation_datasets (
                    dataset_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    current_version INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS evaluation_dataset_versions (
                    dataset_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    cases_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (dataset_id, version),
                    FOREIGN KEY (dataset_id)
                        REFERENCES evaluation_datasets(dataset_id)
                );
                CREATE TABLE IF NOT EXISTS evaluation_runs (
                    evaluation_id TEXT PRIMARY KEY,
                    dataset_id TEXT NOT NULL,
                    dataset_version INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    FOREIGN KEY (dataset_id, dataset_version)
                        REFERENCES evaluation_dataset_versions(dataset_id, version)
                );
                CREATE INDEX IF NOT EXISTS idx_evaluation_runs_dataset
                    ON evaluation_runs(dataset_id, created_at, evaluation_id);
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def save_dataset(
        self, dataset: EvaluationDataset, *, expected_version: int | None = None
    ) -> EvaluationDataset:
        if not isinstance(dataset, EvaluationDataset):
            raise TypeError("dataset must be an EvaluationDataset")
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT current_version FROM evaluation_datasets WHERE dataset_id = ?",
                (dataset.dataset_id,),
            ).fetchone()
            actual = int(row["current_version"]) if row else 0
            if expected_version is not None and (
                not isinstance(expected_version, int)
                or isinstance(expected_version, bool)
                or expected_version < 0
            ):
                raise ValueError("expected_version must be a non-negative integer")
            expected = dataset.version if expected_version is None else expected_version
            if expected != actual:
                raise EvaluationStoreConflict(
                    f"stale dataset {dataset.dataset_id}: expected {expected}, actual {actual}"
                )
            committed = replace(dataset, version=actual + 1)
            now = _utc_now()
            payload = json.dumps(
                [_case_to_dict(case) for case in committed.cases],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if row is None:
                connection.execute(
                    """
                    INSERT INTO evaluation_datasets(dataset_id, name, current_version)
                    VALUES (?, ?, ?)
                    """,
                    (committed.dataset_id, committed.name, committed.version),
                )
            else:
                connection.execute(
                    """
                    UPDATE evaluation_datasets
                    SET name = ?, current_version = ?
                    WHERE dataset_id = ?
                    """,
                    (committed.name, committed.version, committed.dataset_id),
                )
            connection.execute(
                """
                INSERT INTO evaluation_dataset_versions(
                    dataset_id, version, name, cases_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (committed.dataset_id, committed.version, committed.name, payload, now),
            )
            return committed

    def load_dataset(
        self, dataset_id: str, *, version: int | None = None
    ) -> EvaluationDataset | None:
        if not isinstance(dataset_id, str) or not dataset_id.strip():
            raise ValueError("dataset_id must be a non-empty string")
        if version is not None and (
            not isinstance(version, int) or isinstance(version, bool) or version < 1
        ):
            raise ValueError("version must be a positive integer or None")
        with self._connect() as connection:
            if version is None:
                row = connection.execute(
                    """
                    SELECT d.dataset_id, v.name, d.current_version AS version,
                           v.cases_json
                    FROM evaluation_datasets AS d
                    JOIN evaluation_dataset_versions AS v
                      ON v.dataset_id = d.dataset_id
                     AND v.version = d.current_version
                    WHERE d.dataset_id = ?
                    """,
                    (dataset_id,),
                ).fetchone()
            else:
                row = connection.execute(
                    """
                    SELECT d.dataset_id, v.name, v.version, v.cases_json
                    FROM evaluation_datasets AS d
                    JOIN evaluation_dataset_versions AS v
                      ON v.dataset_id = d.dataset_id
                    WHERE d.dataset_id = ? AND v.version = ?
                    """,
                    (dataset_id, version),
                ).fetchone()
        if row is None:
            return None
        cases = tuple(_case_from_dict(item) for item in json.loads(row["cases_json"]))
        return EvaluationDataset(
            dataset_id=row["dataset_id"],
            name=row["name"],
            cases=cases,
            version=int(row["version"]),
        )

    def save_report(
        self, dataset_id: str, dataset_version: int, report: EvaluationReport
    ) -> EvaluationRunRecord:
        if not isinstance(dataset_id, str) or not dataset_id.strip():
            raise ValueError("dataset_id must be a non-empty string")
        if not isinstance(report, EvaluationReport):
            raise TypeError("report must be an EvaluationReport")
        if (
            not isinstance(dataset_version, int)
            or isinstance(dataset_version, bool)
            or dataset_version < 1
        ):
            raise ValueError("dataset_version must be a positive integer")
        evaluation_id = str(uuid4())
        created_at = _utc_now()
        payload = json.dumps(
            _report_to_dict(report), ensure_ascii=False, separators=(",", ":")
        )
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO evaluation_runs(
                    evaluation_id, dataset_id, dataset_version, created_at, report_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (evaluation_id, dataset_id, dataset_version, created_at, payload),
            )
        return EvaluationRunRecord(
            evaluation_id=evaluation_id,
            dataset_id=dataset_id,
            dataset_version=dataset_version,
            created_at=created_at,
            report=report,
        )

    def load_report(self, evaluation_id: str) -> EvaluationRunRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT evaluation_id, dataset_id, dataset_version, created_at, report_json
                FROM evaluation_runs WHERE evaluation_id = ?
                """,
                (evaluation_id,),
            ).fetchone()
        return _record_from_row(row) if row is not None else None

    def list_reports(self, dataset_id: str) -> tuple[EvaluationRunRecord, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT evaluation_id, dataset_id, dataset_version, created_at, report_json
                FROM evaluation_runs
                WHERE dataset_id = ?
                ORDER BY created_at DESC, evaluation_id DESC
                """,
                (dataset_id,),
            ).fetchall()
        return tuple(_record_from_row(row) for row in rows)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _case_to_dict(case: EvaluationCase) -> dict[str, Any]:
    return {
        "case_id": case.case_id,
        "input": case.input,
        "expected_output": case.expected_output,
        "required_phrases": list(case.required_phrases),
        "forbidden_phrases": list(case.forbidden_phrases),
        "max_turns": case.max_turns,
        "max_tool_calls": case.max_tool_calls,
    }


def _case_from_dict(data: dict[str, Any]) -> EvaluationCase:
    return EvaluationCase(
        case_id=data["case_id"],
        input=data["input"],
        expected_output=data.get("expected_output"),
        required_phrases=tuple(data.get("required_phrases", ())),
        forbidden_phrases=tuple(data.get("forbidden_phrases", ())),
        max_turns=data.get("max_turns"),
        max_tool_calls=data.get("max_tool_calls"),
    )


def _report_to_dict(report: EvaluationReport) -> dict[str, Any]:
    return {
        "results": [
            {
                "case_id": result.case_id,
                "run_id": result.run_id,
                "error_type": result.error_type,
                "checks": [
                    {
                        "name": check.name,
                        "passed": check.passed,
                        "message": check.message,
                        "score": check.score,
                    }
                    for check in result.checks
                ],
            }
            for result in report.results
        ]
    }


def _report_from_dict(data: dict[str, Any]) -> EvaluationReport:
    return EvaluationReport(
        results=tuple(
            CaseEvaluation(
                case_id=item["case_id"],
                run_id=item.get("run_id"),
                error_type=item.get("error_type"),
                checks=tuple(
                    EvaluationCheck(
                        name=check["name"],
                        passed=check["passed"],
                        message=check["message"],
                        score=check.get("score"),
                    )
                    for check in item["checks"]
                ),
            )
            for item in data["results"]
        )
    )


def _record_from_row(row: sqlite3.Row) -> EvaluationRunRecord:
    return EvaluationRunRecord(
        evaluation_id=row["evaluation_id"],
        dataset_id=row["dataset_id"],
        dataset_version=int(row["dataset_version"]),
        created_at=row["created_at"],
        report=_report_from_dict(json.loads(row["report_json"])),
    )
