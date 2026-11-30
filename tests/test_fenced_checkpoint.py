from __future__ import annotations

from pathlib import Path

import pytest

from agent_engineering.checkpoint import (
    AgentRunState,
    CheckpointConflict,
    CheckpointLeaseRejected,
    RunStatus,
    SQLiteFencedCheckpointStore,
)
from agent_engineering.models import Message
from agent_engineering.worker import SQLiteWorkerLeaseStore


def make_state(
    run_id: str = "fenced-run", *, version: int = 0, content: str = "initial"
) -> AgentRunState:
    return AgentRunState(
        run_id=run_id,
        status=RunStatus.RUNNING,
        messages=(Message(role="user", content=content),),
        version=version,
    )


def make_stores(database: Path):
    checkpoints = SQLiteFencedCheckpointStore(database)
    leases = SQLiteWorkerLeaseStore(database)
    return checkpoints, leases


def test_fenced_checkpoint_commits_when_lease_is_current(tmp_path: Path) -> None:
    database = tmp_path / "fenced.db"
    checkpoints, leases = make_stores(database)
    lease = leases.acquire("fenced-run", "worker-a", 30, now=100)
    assert lease is not None

    saved = checkpoints.save_fenced(make_state(), lease, now=101)

    assert saved.version == 1
    assert checkpoints.load("fenced-run") == saved


def test_stale_worker_cannot_overwrite_checkpoint_after_takeover(tmp_path: Path) -> None:
    database = tmp_path / "takeover.db"
    checkpoints, leases = make_stores(database)
    old_lease = leases.acquire("fenced-run", "worker-old", 10, now=100)
    assert old_lease is not None
    first = checkpoints.save_fenced(make_state(), old_lease, now=101)

    new_lease = leases.acquire("fenced-run", "worker-new", 10, now=111)
    assert new_lease is not None
    assert new_lease.fencing_token == old_lease.fencing_token + 1

    with pytest.raises(CheckpointLeaseRejected, match="not current"):
        checkpoints.save_fenced(
            make_state(version=first.version, content="stale worker write"),
            old_lease,
            now=112,
        )

    assert checkpoints.load("fenced-run") == first

    recovered = checkpoints.save_fenced(
        make_state(version=first.version, content="new worker write"),
        new_lease,
        now=112,
    )
    assert recovered.version == first.version + 1
    assert recovered.messages[-1].content == "new worker write"


def test_fenced_checkpoint_rejects_expired_lease(tmp_path: Path) -> None:
    checkpoints, leases = make_stores(tmp_path / "expired.db")
    lease = leases.acquire("fenced-run", "worker-a", 5, now=100)
    assert lease is not None

    with pytest.raises(CheckpointLeaseRejected, match="not current"):
        checkpoints.save_fenced(make_state(), lease, now=105)

    assert checkpoints.load("fenced-run") is None


def test_fenced_checkpoint_rejects_lease_for_another_run(tmp_path: Path) -> None:
    checkpoints, leases = make_stores(tmp_path / "mismatch.db")
    lease = leases.acquire("another-run", "worker-a", 30, now=100)
    assert lease is not None

    with pytest.raises(CheckpointLeaseRejected, match="does not match"):
        checkpoints.save_fenced(make_state("fenced-run"), lease, now=101)


def test_fenced_checkpoint_keeps_optimistic_version_check(tmp_path: Path) -> None:
    checkpoints, leases = make_stores(tmp_path / "version.db")
    lease = leases.acquire("fenced-run", "worker-a", 30, now=100)
    assert lease is not None
    first = checkpoints.save_fenced(make_state(), lease, now=101)

    with pytest.raises(CheckpointConflict, match="stale checkpoint"):
        checkpoints.save_fenced(make_state(version=0, content="stale version"), lease, now=102)

    assert checkpoints.load("fenced-run") == first
