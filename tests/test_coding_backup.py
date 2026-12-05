from __future__ import annotations

import asyncio
import os
import sqlite3
from contextlib import closing

import pytest
from test_coding_agent import make_harness

from agent_engineering import (
    CodingHostService,
    CodingRunStatus,
    backup_coding_database,
    inspect_coding_run,
)


def test_wal_snapshot_restores_approval_and_completes_existing_run(tmp_path):
    _, proposal, _, planner, generator, agent = make_harness(tmp_path)
    source = tmp_path / "source.sqlite"
    snapshot = tmp_path / "archive #1.sqlite"
    restored = tmp_path / "restored.sqlite"
    host = CodingHostService(source, agent, repository_id="repo-1", owner_id="source")
    decision = dict(
        expected_fingerprint=proposal.fingerprint, approved_by="operator",
        write_scopes=proposal.write_scopes, validation_profiles=("pytest",),
    )

    async def exercise():
        with closing(sqlite3.connect(source)) as wal:
            assert wal.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
            wal.execute("BEGIN")
            assert wal.execute("SELECT count(*) FROM coding_runs").fetchone() == (0,)
            await host.submit("run", proposal.request)
            assert source.with_name("source.sqlite-wal").exists()
            assert backup_coding_database(source, snapshot) == snapshot
            await host.approve("run", **decision)

        assert inspect_coding_run(snapshot, "run").status is CodingRunStatus.AWAITING_APPROVAL
        assert inspect_coding_run(source, "run").status is CodingRunStatus.APPROVED
        assert not snapshot.with_name("archive #1.sqlite-wal").exists()
        backup_coding_database(snapshot, restored)
        recovery = CodingHostService(restored, agent, repository_id="repo-1", owner_id="recovery")
        assert await recovery.load_proposal("run") == proposal
        await recovery.approve("run", **decision)
        await recovery.dispatcher.run_once()
        assert (await recovery.load_report("run"))["status"] == "succeeded"
        assert inspect_coding_run(restored, "run").final_report_committed
        assert not inspect_coding_run(source, "run").final_report_committed
        assert len(planner.calls) == len(generator.calls) == 1

    asyncio.run(exercise())


def test_backup_fails_without_publishing_invalid_or_replacing_racing_destination(
    tmp_path, monkeypatch,
):
    invalid = tmp_path / "other.sqlite"
    with closing(sqlite3.connect(invalid)) as connection:
        connection.execute("CREATE TABLE other (id INTEGER)")
    destination = tmp_path / "snapshot.sqlite"
    with pytest.raises(ValueError, match="complete Coding Agent database"):
        backup_coding_database(invalid, destination)
    assert not destination.exists()
    missing = tmp_path / "missing.sqlite"
    with pytest.raises(FileNotFoundError):
        backup_coding_database(missing, destination)
    assert not missing.exists()

    _, _, _, _, _, agent = make_harness(tmp_path)
    source = tmp_path / "source.sqlite"
    CodingHostService(source, agent, repository_id="repo-1", owner_id="worker")
    link = os.link

    def racing_link(staging, target):
        target.write_bytes(b"other writer")
        link(staging, target)

    monkeypatch.setattr(os, "link", racing_link)
    with pytest.raises(FileExistsError):
        backup_coding_database(source, destination)
    assert destination.read_bytes() == b"other writer"
    assert list(tmp_path.glob(".coding-backup-*")) == []
