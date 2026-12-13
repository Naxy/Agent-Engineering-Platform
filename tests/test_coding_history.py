import sqlite3
from datetime import UTC, datetime

import pytest

from agent_engineering.coding_history import CodingHistory
from agent_engineering.coding_plan import CodingTaskRequest
from agent_engineering.coding_run_store import SQLiteCodingRunStore
from agent_engineering.durable_coding import CodingRunRecord, CodingRunStatus


def test_missing_database_is_not_created(tmp_path):
    path = tmp_path / "missing.sqlite"
    history = CodingHistory(str(path), "repo")
    assert history.list() == {"enabled": False, "runs": []}
    assert not path.exists()
    with pytest.raises(KeyError):
        history.detail("run-1")


def test_history_is_scoped_and_does_not_expose_request(tmp_path):
    path = tmp_path / "coding.sqlite"
    store = SQLiteCodingRunStore(path)
    now = datetime.now(UTC)
    for repository in ("repo", "other"):
        store.create_run(CodingRunRecord(
            run_id=repository, repository_id=repository,
            request=CodingTaskRequest(repository, "private goal", "private context"),
            proposal=None, approval=None, status=CodingRunStatus.QUEUED,
            phase="queued", version=0, created_at=now, updated_at=now,
        ))
    history = CodingHistory(str(path), "repo")
    runs = history.list()["runs"]
    assert len(runs) == 1
    assert runs[0]["id"] == "repo"
    assert history.detail("repo")["report"] is None
    assert "private" not in str(history.detail("repo"))
    with pytest.raises(KeyError):
        history.detail("other")


def test_corrupt_record_fails_closed(tmp_path):
    path = tmp_path / "coding.sqlite"
    SQLiteCodingRunStore(path)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO coding_runs VALUES (?, ?, ?, ?, ?, ?)",
            ("bad", "repo", 0, "invalid", "2026-01-01", "2026-01-01"),
        )
    with pytest.raises(sqlite3.DatabaseError, match="Invalid coding record"):
        CodingHistory(str(path), "repo").list()


def test_terminal_report_only_exposes_counts(tmp_path):
    import json
    from dataclasses import replace

    from agent_engineering.durable_coding import (
        CodingOperationKind,
        CodingOperationRecord,
        CodingOperationStatus,
    )

    path = tmp_path / "coding.sqlite"
    store = SQLiteCodingRunStore(path)
    now = datetime.now(UTC)
    run = CodingRunRecord(
        "run", "repo", CodingTaskRequest("repo", "private goal"),
        None, None, CodingRunStatus.QUEUED, "queued", 0, now, now,
    )
    store.create_run(run)
    failed = run.transition(CodingRunStatus.FAILED)
    operation = CodingOperationRecord(
        "report", "run", None, CodingOperationKind.FINAL_REPORT, 1,
        CodingOperationStatus.SUCCEEDED, "fingerprint",
        json.dumps({
            "status": "failed", "task_outcomes": [{"summary": "private secret"}],
            "changed_paths": ["private/path"], "validation_results": [],
        }), 2, now, now,
    )
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE coding_runs SET record_json = ?, version = ? WHERE run_id = ?",
            (failed.to_json(), failed.version, "run"),
        )
        db.execute(
            "INSERT INTO coding_operations VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("report", "run", 1, 2, operation.to_json(), now.isoformat(), now.isoformat()),
        )
    detail = CodingHistory(str(path), "repo").detail("run")
    assert detail["report"] == {
        "status": "failed", "tasks": 1, "changed_files": 1, "validations": 0,
    }
    assert "private" not in str(detail)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE coding_operations SET record_json = ? WHERE operation_id = ?",
            (replace(operation, result_json='{"status":"succeeded"}').to_json(), "report"),
        )
    with pytest.raises(sqlite3.DatabaseError, match="Invalid coding report"):
        CodingHistory(str(path), "repo").detail("run")
