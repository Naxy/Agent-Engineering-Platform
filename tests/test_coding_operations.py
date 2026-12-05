from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_coding_agent import make_harness

from agent_engineering import (
    CodingHostService,
    CodingOperationKind,
    CodingOperationRecord,
    CodingOperationStatus,
    CodingRunStatus,
    QueueTaskStatus,
    inspect_coding_run,
)


def test_inspection_tracks_approval_publication_and_final_report(tmp_path, monkeypatch):
    _, proposal, _, _, _, agent = make_harness(tmp_path)
    database = tmp_path / "coding # operations.sqlite"
    host = CodingHostService(database, agent, repository_id="repo-1", owner_id="private-worker")

    async def exercise():
        assert inspect_coding_run(database, "missing") is None
        await host.submit("run-1", proposal.request)
        pending = inspect_coding_run(database, "run-1")
        assert pending.status is CodingRunStatus.AWAITING_APPROVAL
        assert pending.queue_status is None
        assert not pending.publication_pending
        assert not pending.final_report_committed

        decision = dict(
            expected_fingerprint=proposal.fingerprint, approved_by="private-operator",
            write_scopes=proposal.write_scopes, validation_profiles=("pytest",),
        )

        def fail(*args, **kwargs):
            raise RuntimeError("private publication failure")

        with monkeypatch.context() as injected:
            injected.setattr(host.dispatcher.queue, "submit", fail)
            with pytest.raises(RuntimeError):
                await host.approve("run-1", **decision)
        approved = inspect_coding_run(database, "run-1")
        assert approved.status is CodingRunStatus.APPROVED
        assert approved.publication_pending
        assert approved.queue_status is None
        await host.approve("run-1", **decision)
        queued = inspect_coding_run(database, "run-1")
        assert queued.queue_status is QueueTaskStatus.PENDING
        assert (queued.attempts, queued.max_attempts) == (0, 3)
        assert not queued.publication_pending
        await host.dispatcher.run_once()

    asyncio.run(exercise())
    completed = inspect_coding_run(database, "run-1")
    assert completed.status is CodingRunStatus.SUCCEEDED
    assert completed.queue_status is QueueTaskStatus.COMPLETED
    assert completed.final_report_committed
    assert completed.unresolved_operations == 0

    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root / "agent_python" / "src")}
    command = [sys.executable, str(root / "examples" / "coding_run_status.py")]
    before = database.read_bytes()
    result = subprocess.run(
        [*command, str(database), "run-1"], env=env, capture_output=True,
        text=True, check=True, timeout=15,
    )
    assert json.loads(result.stdout)["final_report_committed"] is True
    for value in ("private-", proposal.request.goal, "src/app.py"):
        assert value not in result.stdout
    assert database.read_bytes() == before
    missing = tmp_path / "absent.sqlite"
    result = subprocess.run(
        [*command, str(missing), "run-1"], env=env, capture_output=True,
        text=True, check=False, timeout=15,
    )
    assert result.returncode == 2
    assert not missing.exists()


def test_inspection_distinguishes_worker_lease_expired_queue_claim_and_dead_letter(tmp_path):
    _, proposal, _, _, _, agent = make_harness(tmp_path)
    database = tmp_path / "coding.sqlite"
    host = CodingHostService(database, agent, repository_id="repo-1", owner_id="worker")

    async def seed():
        await host.submit("run-2", proposal.request)
        await host.approve(
            "run-2", expected_fingerprint=proposal.fingerprint, approved_by="operator",
        )

        async def interrupt(context):
            current = await context.load_run()
            await context.save_run(
                current.transition(CodingRunStatus.EXECUTING), expected_version=current.version,
            )
            now = datetime.now(UTC)
            intent = await context.create_operation(CodingOperationRecord(
                "interrupted", "run-2", None, CodingOperationKind.VALIDATION, 0,
                CodingOperationStatus.INTENT, "fingerprint", None, 0, now, now,
            ))
            await context.save_operation(
                intent.transition(CodingOperationStatus.STARTED, result={"private": "example"}),
                expected_version=intent.version,
            )
            status = inspect_coding_run(database, "run-2")
            assert status.worker_lease_active
            assert status.unresolved_operations == 1

        await host.dispatcher.worker.run_with_lease("run-2", interrupt)

    asyncio.run(seed())
    claim = host.dispatcher.queue.claim("expired", lease_seconds=30)
    assert claim is not None
    assert not inspect_coding_run(database, "run-2").queue_claim_expired
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("UPDATE agent_run_queue SET lease_expires_at=0 WHERE run_id='run-2'")
    stale = inspect_coding_run(database, "run-2")
    assert stale.queue_claim_expired
    assert not stale.worker_lease_active
    replacement = host.dispatcher.queue.claim("replacement", lease_seconds=30)
    host.dispatcher.queue.dead_letter(replacement, "private diagnostic")
    dead = inspect_coding_run(database, "run-2")
    assert dead.queue_status is QueueTaskStatus.DEAD
    assert not dead.queue_claim_expired
    assert dead.unresolved_operations == 1
