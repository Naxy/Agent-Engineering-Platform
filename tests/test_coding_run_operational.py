"""Process-level checks for the durable SQLite coding dispatch boundary."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import pytest
from test_coding_run_dispatcher import persist_report
from test_coding_run_patch_executor import setup

from agent_engineering.coding_run_dispatcher import DurableCodingRunDispatcher
from agent_engineering.coding_run_patch_executor import (
    apply_patch_durably,
    reconcile_interrupted_patch_in_workspace,
)
from agent_engineering.coding_run_reconciliation import PatchRecoveryAction
from agent_engineering.coding_run_store import CodingRunLeaseRejected, SQLiteCodingRunStore
from agent_engineering.coding_run_worker import AsyncCodingRunWorker
from agent_engineering.durable_coding import (
    CodingOperationStatus,
    CodingRunRecord,
    CodingRunStatus,
)
from agent_engineering.patch_application import FilePatch, ScopedPatchApplier
from agent_engineering.queue import QueueLeaseLost, QueueTaskStatus, SQLiteRunQueue
from agent_engineering.repository_workspace import LocalRepositoryWorkspace
from agent_engineering.worker import SQLiteWorkerLeaseStore

_RUN_ID = "operational-acceptance"
_PATCH_ID = "operational-patch"
_REPORT_ID = "operational-report"


def _dispatcher(database, mode, handler, *, queue_type=SQLiteRunQueue):
    store = SQLiteCodingRunStore(database)
    worker = AsyncCodingRunWorker(
        store=store,
        lease_store=SQLiteWorkerLeaseStore(database),
        handler=handler,
        owner_id=f"{mode}-worker",
        lease_seconds=2,
    )
    return DurableCodingRunDispatcher(
        queue=queue_type(database),
        store=store,
        worker=worker,
        owner_id=f"{mode}-dispatcher",
        queue_lease_seconds=2,
        retry_delay_seconds=0,
    )


class _ExitAfterReplacement(ScopedPatchApplier):
    @staticmethod
    def _atomic_replace(target, content, previous_mode):
        ScopedPatchApplier._atomic_replace(target, content, previous_mode)
        os._exit(81)


class _ExitBeforeQueueCompletion(SQLiteRunQueue):
    def complete(self, task, *, now=None):
        os._exit(82)


class _RecoveryHandler:
    def __init__(self, root, mode):
        self.root = root
        self.mode = mode

    async def execute(self, context):
        assert self.mode != "finish", "completed reports must bypass the handler"
        run = await context.load_run()
        workspace = LocalRepositoryWorkspace(self.root)
        if self.mode == "patch-crash":
            await apply_patch_durably(
                context,
                _ExitAfterReplacement(workspace),
                FilePatch("src/app.py", "value = 1\n", "value = 2\n"),
                proposal=run.proposal,
                approval=run.approval,
                task_id="implement",
                operation_id=_PATCH_ID,
            )
            pytest.fail("expected abrupt exit after replacement")
        if self.mode == "conflict-review":
            recovered = await reconcile_interrupted_patch_in_workspace(
                context, ScopedPatchApplier(workspace), _PATCH_ID
            )
            assert recovered.recovery_action is PatchRecoveryAction.NEEDS_REVIEW
            assert (await context.load_run()).status is CodingRunStatus.NEEDS_REVIEW
            return None
        if self.mode == "report-crash":
            recovered = await reconcile_interrupted_patch_in_workspace(
                context, ScopedPatchApplier(workspace), _PATCH_ID
            )
            assert recovered.recovery_action is PatchRecoveryAction.COMPLETE_OPERATION
            await persist_report(
                context,
                operation_id=_REPORT_ID,
                sequence=recovered.operation.sequence + 1,
                result={"patch_recovered": True},
            )
            await context.save_run(
                run.transition(CodingRunStatus.SUCCEEDED), expected_version=run.version
            )
        return {"patch_recovered": True}


def _dispatch_in_child(database, root, mode):
    queue_type = _ExitBeforeQueueCompletion if mode == "report-crash" else SQLiteRunQueue
    dispatcher = _dispatcher(database, mode, _RecoveryHandler(root, mode), queue_type=queue_type)
    result = asyncio.run(dispatcher.run_once())
    if mode == "conflict-review":
        assert result.task.status in {QueueTaskStatus.PENDING, QueueTaskStatus.DEAD}
        assert "requires a terminal run and final report" in result.error
        return
    assert result is not None and result.error is None
    assert result.task.status is QueueTaskStatus.COMPLETED
    assert result.result == {"patch_recovered": True}


def _run_child(database, root, mode):
    tests = Path(__file__).resolve().parent
    source = tests.parent / "agent_python" / "src"
    return subprocess.run(
        [
            sys.executable, "-c",
            "from test_coding_run_operational import _dispatch_in_child;"
            "import sys; _dispatch_in_child(*sys.argv[1:])",
            str(database), str(root), mode,
        ],
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(tests), str(source)))},
        timeout=15,
        capture_output=True,
        text=True,
        check=False,
    )


def _prepare_run(database, proposal, approval):
    store = SQLiteCodingRunStore(database)
    now = datetime.now(UTC)
    run = store.create_run(CodingRunRecord(
        _RUN_ID, proposal.request.repository_id, proposal.request, None, None,
        CodingRunStatus.QUEUED, "queued", 0, now, now,
    ))
    leases = SQLiteWorkerLeaseStore(database)
    lease = leases.acquire(_RUN_ID, "prepare", 10)
    assert lease is not None
    for status, fields in (
        (CodingRunStatus.PREPARING, {}),
        (CodingRunStatus.AWAITING_APPROVAL, {"proposal": proposal}),
        (CodingRunStatus.APPROVED, {"approval": approval}),
        (CodingRunStatus.EXECUTING, {}),
    ):
        run = store.save_run_fenced(
            run.transition(status, **fields), lease, expected_version=run.version
        )
    assert leases.release(lease)
    SQLiteRunQueue(database).submit(_RUN_ID, _RUN_ID)
    return run


def _wait_for_expiry(*deadlines):
    time.sleep(max(0, max(deadlines) - time.time()) + 0.02)


def test_patch_and_report_survive_process_loss_and_queue_reclaim(tmp_path):
    root, target, _, proposal, approval, _, _ = setup(tmp_path)
    database = tmp_path / "operational.sqlite"
    original_run = _prepare_run(database, proposal, approval)
    store = SQLiteCodingRunStore(database)
    leases = SQLiteWorkerLeaseStore(database)
    queue = SQLiteRunQueue(database)

    crashed = _run_child(database, root, "patch-crash")
    assert crashed.returncode == 81, crashed.stderr
    prior_lease = leases.load(_RUN_ID)
    prior_claim = queue.load(_RUN_ID)
    assert prior_lease is not None and prior_claim is not None
    assert prior_claim.status is QueueTaskStatus.CLAIMED
    started = store.load_operation(_PATCH_ID)
    assert started.status is CodingOperationStatus.STARTED
    assert target.read_text(encoding="utf-8") == "value = 2\n"

    _wait_for_expiry(prior_lease.expires_at, prior_claim.lease_expires_at)
    recovered = _run_child(database, root, "report-crash")
    assert recovered.returncode == 82, recovered.stderr
    claim_after_report = queue.load(_RUN_ID)
    assert claim_after_report.status is QueueTaskStatus.CLAIMED
    assert claim_after_report.lease_token > prior_claim.lease_token
    saved = store.load_run(_RUN_ID)
    assert saved.status is CodingRunStatus.SUCCEEDED
    assert saved.proposal.fingerprint == proposal.fingerprint
    assert saved.approval == approval
    report = store.load_operation(_REPORT_ID)
    assert report.status is CodingOperationStatus.SUCCEEDED
    assert store.load_operation(_PATCH_ID).status is CodingOperationStatus.SUCCEEDED

    with pytest.raises(CodingRunLeaseRejected):
        store.save_run_fenced(
            original_run.transition(CodingRunStatus.NEEDS_REVIEW),
            prior_lease,
            expected_version=original_run.version,
            now=prior_lease.expires_at - 0.01,
        )
    with pytest.raises(CodingRunLeaseRejected):
        store.save_operation_fenced(
            started.transition(CodingOperationStatus.UNKNOWN),
            prior_lease,
            expected_version=started.version,
            now=prior_lease.expires_at - 0.01,
        )
    with pytest.raises(QueueLeaseLost):
        queue.complete(prior_claim, now=prior_claim.lease_expires_at - 0.01)

    _wait_for_expiry(claim_after_report.lease_expires_at)
    finished = _run_child(database, root, "finish")
    assert finished.returncode == 0, finished.stderr
    assert queue.load(_RUN_ID).status is QueueTaskStatus.COMPLETED
    assert queue.load(_RUN_ID).attempts == 3
    assert store.load_operation(_REPORT_ID) == report
    assert len(store.list_operations(_RUN_ID)) == 2
    assert target.read_text(encoding="utf-8") == "value = 2\n"


def test_reclaimed_patch_conflict_preserves_external_edit_through_dead_letter(tmp_path):
    root, target, _, proposal, approval, _, _ = setup(tmp_path)
    database = tmp_path / "conflict.sqlite"
    _prepare_run(database, proposal, approval)
    store = SQLiteCodingRunStore(database)
    leases = SQLiteWorkerLeaseStore(database)
    queue = SQLiteRunQueue(database)

    crashed = _run_child(database, root, "patch-crash")
    assert crashed.returncode == 81, crashed.stderr
    prior_lease = leases.load(_RUN_ID)
    prior_claim = queue.load(_RUN_ID)
    assert prior_lease is not None and prior_claim is not None
    assert store.load_operation(_PATCH_ID).status is CodingOperationStatus.STARTED
    target.write_text("external edit\n", encoding="utf-8")
    _wait_for_expiry(prior_lease.expires_at, prior_claim.lease_expires_at)

    for expected in (QueueTaskStatus.PENDING, QueueTaskStatus.DEAD):
        recovered = _run_child(database, root, "conflict-review")
        assert recovered.returncode == 0, recovered.stderr
        assert queue.load(_RUN_ID).status is expected
        assert store.load_run(_RUN_ID).status is CodingRunStatus.NEEDS_REVIEW
        operations = store.list_operations(_RUN_ID)
        assert len(operations) == 1
        assert operations[0].status is CodingOperationStatus.UNKNOWN
        assert target.read_text(encoding="utf-8") == "external edit\n"


def test_shutdown_drains_in_flight_sqlite_claim(tmp_path):
    claim_started = Event()
    allow_claim = Event()

    class PausedClaimQueue(SQLiteRunQueue):
        def claim(self, owner_id, lease_seconds, *, now=None):
            claim_started.set()
            assert allow_claim.wait(timeout=5)
            return super().claim(owner_id, lease_seconds, now=now)

    class Handler:
        async def execute(self, context):
            run = await context.load_run()
            assert run.status is CodingRunStatus.EXECUTING
            await persist_report(
                context, operation_id=_REPORT_ID, sequence=0, result={"drained": True}
            )
            await context.save_run(
                run.transition(CodingRunStatus.SUCCEEDED), expected_version=run.version
            )

    _, _, _, proposal, approval, _, _ = setup(tmp_path)
    database = tmp_path / "shutdown.sqlite"
    _prepare_run(database, proposal, approval)
    dispatcher = _dispatcher(database, "shutdown", Handler(), queue_type=PausedClaimQueue)

    async def exercise():
        caller_can_return = asyncio.Event()

        async def caller():
            result = await dispatcher.run_once()
            await caller_can_return.wait()
            return result

        dispatch = asyncio.create_task(caller())
        try:
            assert await asyncio.to_thread(claim_started.wait, 5)
            shutdown = asyncio.create_task(dispatcher.shutdown())
            await asyncio.sleep(0)
            assert not shutdown.done()
            allow_claim.set()
            await asyncio.wait_for(shutdown, timeout=5)
            assert not dispatch.done()
            assert dispatcher.queue.load(_RUN_ID).status is QueueTaskStatus.COMPLETED
        finally:
            allow_claim.set()
            caller_can_return.set()
        assert (await dispatch).task.status is QueueTaskStatus.COMPLETED
        assert await dispatcher.run_once() is None

    asyncio.run(exercise())
