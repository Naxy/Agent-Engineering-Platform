from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock

import pytest
from test_validation import docker_test_settings, isolated_runner, make_runner

from agent_engineering.coding_run_reconciliation import ValidationRecoveryAction
from agent_engineering.coding_run_store import SQLiteCodingRunStore
from agent_engineering.coding_run_validation_executor import (
    reconcile_interrupted_validation,
    run_validation_durably,
)
from agent_engineering.coding_run_worker import CodingRunExecutionContext
from agent_engineering.durable_coding import (
    CodingOperationStatus,
    CodingRunRecord,
    CodingRunStatus,
)
from agent_engineering.repository_workspace import LocalRepositoryWorkspace
from agent_engineering.validation import ValidationPolicy, ValidationProfile, ValidationRunner
from agent_engineering.worker import SQLiteWorkerLeaseStore

_RUN_ID = "validation-run"


def _runner(root, *, retry_safe=True):
    code = "with open('invocations', 'a') as marker: marker.write('invoked\\n')"
    profile = ValidationProfile("pytest", sys.executable, ("-c", code), retry_safe=retry_safe)
    return ValidationRunner(LocalRepositoryWorkspace(root), ValidationPolicy((profile,)))


def _context(database, store, owner, *, now=None):
    leases = SQLiteWorkerLeaseStore(database)
    lease = leases.acquire(_RUN_ID, owner, 30, now=now)
    assert lease is not None
    context = CodingRunExecutionContext(_RUN_ID, store, lambda: lease, RLock(), lambda: None)
    return context, leases, lease


def _prepare_validation(tmp_path):
    root, proposal, approval, _ = make_runner(tmp_path, args=("-c", "pass"))
    database = tmp_path / "coding.sqlite"
    store = SQLiteCodingRunStore(database)
    now = datetime.now(UTC)
    run = store.create_run(CodingRunRecord(
        run_id=_RUN_ID,
        repository_id="repo-1",
        request=proposal.request,
        proposal=None,
        approval=None,
        status=CodingRunStatus.QUEUED,
        phase="queued",
        version=0,
        created_at=now,
        updated_at=now,
    ))
    _, leases, lease = _context(database, store, "prepare")
    for status, fields in (
        (CodingRunStatus.PREPARING, {}),
        (CodingRunStatus.AWAITING_APPROVAL, {"proposal": proposal}),
        (CodingRunStatus.APPROVED, {"approval": approval}),
        (CodingRunStatus.EXECUTING, {}),
        (CodingRunStatus.VALIDATING, {}),
    ):
        run = store.save_run_fenced(
            run.transition(status, **fields), lease, expected_version=run.version
        )
    assert leases.release(lease)
    return root, database


def test_isolated_validation_persists_execution_identity_and_replays_result(tmp_path):
    docker, image = docker_test_settings()
    root, database = _prepare_validation(tmp_path)
    store = SQLiteCodingRunStore(database)
    context, _, _ = _context(database, store, "isolated-worker")
    runner = isolated_runner(
        _runner(root), docker=docker, image=image, args=("-c", "echo checked"),
    )

    async def execute():
        op_id = "sandbox-test"
        first = await run_validation_durably(context, runner, "pytest", operation_id=op_id)
        assert first.status == "passed", first.stderr
        assert first.stdout.strip() == "checked"
        operation = await context.load_operation(op_id)
        isolation = json.loads(operation.result_json)["isolation"]
        assert isolation["backend"] == "docker"
        assert isolation["image"] == image
        assert isolation["container_name"].startswith("aep-validation-")
        replay = await run_validation_durably(context, runner, "pytest", operation_id=op_id)
        assert first == replay
        changed = replace(runner.policy.profiles[0].sandbox, max_processes=10)
        new_profile = replace(runner.policy.profiles[0], sandbox=changed)
        changed_runner = ValidationRunner(runner.workspace, ValidationPolicy((new_profile,)))
        with pytest.raises(ValueError, match="operation ID"):
            await run_validation_durably(context, changed_runner, "pytest", operation_id=op_id)

    asyncio.run(execute())


class _ExitBeforeResultCommit(SQLiteCodingRunStore):
    def save_operation_fenced(self, record, lease, *, expected_version, now=None):
        if record.status is CodingOperationStatus.SUCCEEDED:
            os._exit(71)
        return super().save_operation_fenced(
            record, lease, expected_version=expected_version, now=now
        )


def _crash_after_validation(database, root):
    store = _ExitBeforeResultCommit(database)
    context, _, _ = _context(database, store, "crashing-worker")
    asyncio.run(run_validation_durably(context, _runner(root), "pytest", operation_id="first"))


def test_process_crash_leaves_started_and_recovery_requires_quiescence(tmp_path):
    root, database = _prepare_validation(tmp_path)
    tests = Path(__file__).resolve().parent
    source = tests.parent / "agent_python" / "src"
    child = subprocess.run(
        [
            sys.executable, "-c",
            "from test_coding_run_validation_executor import _crash_after_validation;"
            "import sys; _crash_after_validation(*sys.argv[1:])",
            str(database), str(root),
        ],
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(tests), str(source)))},
        timeout=15,
        check=False,
    )
    assert child.returncode == 71
    store = SQLiteCodingRunStore(database)
    prior = SQLiteWorkerLeaseStore(database).load(_RUN_ID)
    assert prior is not None
    context, _, lease = _context(database, store, "restarted", now=prior.expires_at)
    assert lease.fencing_token > prior.fencing_token

    async def recover():
        runner = _runner(root)
        assert (await context.load_operation("first")).status is CodingOperationStatus.STARTED
        assert (root / "invocations").read_text().splitlines() == ["invoked"]
        with pytest.raises(ValueError, match="reconcile"):
            await run_validation_durably(context, runner, "pytest", operation_id="second")

        decision = await reconcile_interrupted_validation(context, runner, "first")
        assert decision is ValidationRecoveryAction.NEEDS_REVIEW
        run = await context.load_run()
        assert run.status is CodingRunStatus.NEEDS_REVIEW
        assert (await context.load_operation("first")).status is CodingOperationStatus.UNKNOWN

        # The injected exit is reached only after this single-process check returned.
        changed = _runner(root, retry_safe=False)
        assert await reconcile_interrupted_validation(
            context, changed, "first", prior_process_quiesced=True
        ) is ValidationRecoveryAction.NEEDS_REVIEW
        assert await reconcile_interrupted_validation(
            context, runner, "first", prior_process_quiesced=True
        ) is ValidationRecoveryAction.RETRY_AS_NEW_OPERATION
        await context.save_run(
            run.transition(CodingRunStatus.VALIDATING), expected_version=run.version
        )
        with pytest.raises(ValueError, match="already used"):
            await run_validation_durably(context, runner, "pytest", operation_id="first")
        result = await run_validation_durably(context, runner, "pytest", operation_id="second")
        assert result.status == "passed"
        assert await run_validation_durably(
            context, runner, "pytest", operation_id="second"
        ) == result
        assert (root / "invocations").read_text().splitlines() == ["invoked", "invoked"]
        assert [item.sequence for item in await context.list_operations()] == [0, 1]

    asyncio.run(recover())


def test_failed_validation_result_is_persisted_and_replayed(tmp_path):
    root, database = _prepare_validation(tmp_path)
    store = SQLiteCodingRunStore(database)
    context, _, _ = _context(database, store, "worker")
    profile = replace(
        _runner(root).policy.profiles[0], args=("-c", "print('failed'); raise SystemExit(7)")
    )
    runner = ValidationRunner(LocalRepositoryWorkspace(root), ValidationPolicy((profile,)))

    async def execute():
        result = await run_validation_durably(context, runner, "pytest", operation_id="failed")
        assert result.exit_code == 7
        assert result.stdout.strip() == "failed"
        assert store.load_operation("failed").status is CodingOperationStatus.FAILED
        assert await run_validation_durably(
            context, runner, "pytest", operation_id="failed"
        ) == result

    asyncio.run(execute())


def test_start_write_failure_leaves_intent_and_never_spawns(tmp_path):
    class RejectStart(SQLiteCodingRunStore):
        def save_operation_fenced(self, record, lease, *, expected_version, now=None):
            if record.status is CodingOperationStatus.STARTED:
                raise RuntimeError("injected STARTED write failure")
            return super().save_operation_fenced(
                record, lease, expected_version=expected_version, now=now
            )

    root, database = _prepare_validation(tmp_path)
    context, _, _ = _context(database, RejectStart(database), "worker")
    runner = _runner(root, retry_safe=False)

    async def execute():
        with pytest.raises(RuntimeError, match="injected STARTED write failure"):
            await run_validation_durably(context, runner, "pytest", operation_id="before-spawn")
        assert not (root / "invocations").exists()
        operation = await context.load_operation("before-spawn")
        assert operation.status is CodingOperationStatus.INTENT
        assert await reconcile_interrupted_validation(
            context, runner, operation.operation_id
        ) is ValidationRecoveryAction.RETRY_AS_NEW_OPERATION
        assert (await context.load_operation(operation.operation_id)).status is (
            CodingOperationStatus.FAILED
        )

    asyncio.run(execute())
