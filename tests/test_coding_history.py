from datetime import datetime, timezone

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
    now = datetime.now(timezone.utc)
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
