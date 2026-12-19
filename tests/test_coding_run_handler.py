from __future__ import annotations

import asyncio
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_coding_agent import FakePatchGenerator, FakePlanner, make_harness, make_proposal

from agent_engineering import create_sqlite_coding_dispatcher
from agent_engineering.coding_agent import CodingAgentOrchestrator
from agent_engineering.coding_plan import (
    InMemoryPlanApprovalStore,
    PlanApprovalService,
    TaskWriteScope,
)
from agent_engineering.coding_run_dispatcher import DurableCodingRunDispatcher
from agent_engineering.coding_run_handler import DurableCodingRunHandler
from agent_engineering.coding_run_store import SQLiteCodingRunStore
from agent_engineering.coding_run_worker import AsyncCodingRunWorker
from agent_engineering.durable_coding import (
    CodingOperationKind,
    CodingOperationRecord,
    CodingOperationStatus,
    CodingRunStatus,
    DurableCodingError,
)
from agent_engineering.patch_application import (
    FilePatch,
    PatchApplicationPolicy,
    ScopedPatchApplier,
)
from agent_engineering.queue import QueueTaskStatus, SQLiteRunQueue
from agent_engineering.repository_workspace import LocalRepositoryWorkspace
from agent_engineering.task_execution_store import SQLiteTaskExecutionStore
from agent_engineering.validation import ValidationPolicy, ValidationProfile, ValidationRunner
from agent_engineering.worker import SQLiteWorkerLeaseStore
from agent_engineering.workspace_mutation import workspace_mutation

_RUN_ID = "durable-coding-run"
_LEASE_SECONDS = 5


def _proposal():
    proposal = make_proposal()
    return replace(
        proposal,
        write_scopes=(*proposal.write_scopes, TaskWriteScope("inspect", ("src/context.py",))),
    )


class _RecordingGenerator:
    def __init__(self, root):
        self.root = root

    def generate(self, task, *, approved_paths, file_contents):
        with (self.root / "generation.log").open("a", encoding="utf-8") as log:
            log.write(f"{task.task_id}\n")
        if task.task_id == "inspect":
            return (FilePatch("src/context.py", None, "context = True\n"),)
        return (
            FilePatch("src/app.py", "value = 1\n", "value = 2\n"),
            FilePatch("src/new.py", None, "created = True\n"),
        )


def _agent(root):
    workspace = LocalRepositoryWorkspace(root)
    profile = ValidationProfile(
        "pytest", sys.executable,
        ("-c", "with open('validation.log', 'a') as log: log.write('checked\\n')"),
    )
    return CodingAgentOrchestrator(
        workspace=workspace,
        planner=FakePlanner(_proposal()),
        patch_generator=_RecordingGenerator(root),
        patch_applier=ScopedPatchApplier(workspace),
        validation_runner=ValidationRunner(workspace, ValidationPolicy((profile,))),
    )


def _admit(dispatcher, agent):
    proposal = agent.prepare(_proposal().request)
    approval = PlanApprovalService(InMemoryPlanApprovalStore()).approve(
        proposal,
        approved_by="owner",
        approved_write_scopes=proposal.write_scopes,
        approved_validation_profiles=("pytest",),
    )
    queued = asyncio.run(dispatcher.submit_approved(_RUN_ID, proposal, approval))
    assert queued.status is QueueTaskStatus.PENDING
    assert dispatcher.store.load_run(_RUN_ID).approval == approval
    return proposal, approval


class _CrashAtBoundary(SQLiteCodingRunStore):
    def __init__(self, database, point):
        super().__init__(database)
        self.point = point

    def save_operation_fenced(self, record, lease, *, expected_version, now=None):
        if record.status is CodingOperationStatus.SUCCEEDED and (
            (self.point == "patch" and record.kind is CodingOperationKind.PATCH_APPLICATION
             and record.task_id == "implement")
            or (self.point == "validation" and record.kind is CodingOperationKind.VALIDATION)
        ):
            os._exit(91)
        return super().save_operation_fenced(
            record, lease, expected_version=expected_version, now=now
        )

    def save_run_fenced(self, record, lease, *, expected_version, now=None):
        if self.point == "report" and record.status is CodingRunStatus.SUCCEEDED:
            os._exit(91)
        return super().save_run_fenced(record, lease, expected_version=expected_version, now=now)


def _crashing_worker(database, root, point):
    store = _CrashAtBoundary(database, point)
    handler = DurableCodingRunHandler(
        _agent(Path(root)), SQLiteTaskExecutionStore(database), repository_id="repo-1",
        task_lease_seconds=_LEASE_SECONDS,
    )
    worker = AsyncCodingRunWorker(
        store=store, lease_store=SQLiteWorkerLeaseStore(database), handler=handler,
        owner_id="prior", lease_seconds=_LEASE_SECONDS,
    )
    dispatcher = DurableCodingRunDispatcher(
        store=store, queue=SQLiteRunQueue(database), worker=worker,
        owner_id="prior", queue_lease_seconds=_LEASE_SECONDS, retry_delay_seconds=0,
    )
    outcome = asyncio.run(dispatcher.run_once())
    raise AssertionError(f"worker returned before crash boundary {point}: {outcome!r}")


@pytest.mark.parametrize("point", ["patch", "validation", "report"])
def test_production_handler_recovers_real_worker_process_loss(tmp_path, point):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    target = root / "src" / "app.py"
    target.write_text("value = 1\n", encoding="utf-8")
    database = tmp_path / "coding.sqlite"
    agent = _agent(root)
    dispatcher = create_sqlite_coding_dispatcher(
        database, agent, repository_id="repo-1", owner_id="replacement", retry_delay_seconds=0,
    )
    proposal, approval = _admit(dispatcher, agent)

    tests = Path(__file__).resolve().parent
    source = tests.parent / "agent_python" / "src"
    child = subprocess.run(
        [
            sys.executable, "-c",
            "from test_coding_run_handler import _crashing_worker;"
            "import sys; _crashing_worker(*sys.argv[1:])",
            str(database), str(root), point,
        ],
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(tests), str(source)))},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert child.returncode == 91, child.stderr
    claim = dispatcher.queue.load(_RUN_ID)
    lease = SQLiteWorkerLeaseStore(database).load(_RUN_ID)
    assert claim.status is QueueTaskStatus.CLAIMED
    assert lease is not None
    assert target.read_text(encoding="utf-8") == "value = 2\n"
    assert (root / "generation.log").read_text().splitlines() == ["inspect", "implement"]
    if point == "patch":
        assert not (root / "src" / "new.py").exists()
        assert not (root / "validation.log").exists()
    with closing(sqlite3.connect(database)) as connection:
        task_expiry = connection.execute("SELECT MAX(expires_at) FROM task_leases").fetchone()[0]
    expires_at = max(claim.lease_expires_at, lease.expires_at, task_expiry or 0)
    time.sleep(max(0, expires_at - time.time()) + 0.02)

    result = asyncio.run(dispatcher.run_once())
    assert result.task.lease_token > claim.lease_token
    run = dispatcher.store.load_run(_RUN_ID)
    assert (run.proposal, run.approval) == (proposal, approval)
    operations = dispatcher.store.list_operations(_RUN_ID)
    assert (root / "generation.log").read_text().splitlines() == ["inspect", "implement"]
    assert (root / "validation.log").read_text().splitlines() == ["checked"]
    assert (root / "src" / "new.py").read_text(encoding="utf-8") == "created = True\n"
    if point == "validation":
        assert result.task.status is QueueTaskStatus.PENDING
        assert run.status is CodingRunStatus.NEEDS_REVIEW
        assert operations[-1].kind is CodingOperationKind.VALIDATION
        assert operations[-1].status is CodingOperationStatus.UNKNOWN
    else:
        assert result.task.status is QueueTaskStatus.COMPLETED
        assert run.status is CodingRunStatus.SUCCEEDED
        assert result.result["status"] == "succeeded", result.result
        assert result.result["changed_paths"] == ["src/context.py", "src/app.py", "src/new.py"]
        assert {task["status"] for task in result.result["task_outcomes"]} == {"completed"}
        assert operations[-1].kind is CodingOperationKind.FINAL_REPORT
        assert sum(op.kind is CodingOperationKind.PATCH_APPLICATION for op in operations) == 3
        reviewed = result.result["review"]["patches"]
        assert [item["path"] for item in reviewed] == result.result["changed_paths"]
        assert "-value = 1\n+value = 2\n" in reviewed[1]["diff"]
        assert asyncio.run(dispatcher.load_report(_RUN_ID)) == result.result


def test_submit_approved_is_idempotent_and_rejects_mismatched_approval(tmp_path):
    root, proposal, approval, _, generator, agent = make_harness(tmp_path)
    dispatcher = create_sqlite_coding_dispatcher(
        tmp_path / "coding.sqlite", agent, repository_id="repo-1", owner_id="worker",
    )

    async def scenario():
        with pytest.raises(DurableCodingError, match="fingerprint"):
            await dispatcher.submit_approved(
                _RUN_ID, proposal, replace(approval, plan_fingerprint="0" * 64)
            )
        assert dispatcher.store.load_run(_RUN_ID) is None
        queued = await dispatcher.submit_approved(_RUN_ID, proposal, approval)
        assert await dispatcher.submit_approved(_RUN_ID, proposal, approval) == queued
        assert generator.calls == []
        assert (root / "src" / "app.py").read_text(encoding="utf-8") == "value = 1\n"
        result = await dispatcher.run_once()
        assert result.task.status is QueueTaskStatus.COMPLETED
        assert len(generator.calls) == 1
        assert result.result["validation_results"][0]["status"] == "passed"

    asyncio.run(scenario())


@pytest.mark.parametrize("external_edit", [False, True])
def test_workspace_contention_preserves_candidates_and_defers_task(tmp_path, external_edit):
    root, proposal, approval, _, generator, agent = make_harness(tmp_path)
    dispatcher = create_sqlite_coding_dispatcher(
        tmp_path / "coding.sqlite", agent, repository_id="repo-1", owner_id="worker",
        retry_delay_seconds=0,
    )

    async def scenario():
        await dispatcher.submit_approved(_RUN_ID, proposal, approval)
        with workspace_mutation(root):
            first = await dispatcher.run_once()
        assert first.task.status is QueueTaskStatus.PENDING
        assert "workspace mutation lock is busy" in first.error
        operations = dispatcher.store.list_operations(_RUN_ID)
        assert len(operations) == 1
        assert operations[0].kind is CodingOperationKind.PATCH_GENERATION
        assert operations[0].status is CodingOperationStatus.SUCCEEDED
        assert len(generator.calls) == 1

        target = root / "src" / "app.py"
        if external_edit:
            target.write_text("external edit\n", encoding="utf-8")
        outcome = await dispatcher.run_once()
        assert len(generator.calls) == 1
        run = dispatcher.store.load_run(_RUN_ID)
        if external_edit:
            assert outcome.task.status is QueueTaskStatus.PENDING
            assert run.status is CodingRunStatus.NEEDS_REVIEW
            assert target.read_text(encoding="utf-8") == "external edit\n"
            assert not (root / "src" / "new.py").exists()
        else:
            assert outcome.task.status is QueueTaskStatus.COMPLETED
            assert run.status is CodingRunStatus.SUCCEEDED
            assert target.read_text(encoding="utf-8") == "value = 2\n"

    asyncio.run(scenario())


def test_handler_does_not_replay_operations_created_by_a_different_host(tmp_path):
    root, proposal, approval, _, generator, agent = make_harness(tmp_path)
    dispatcher = create_sqlite_coding_dispatcher(
        tmp_path / "coding.sqlite", agent, repository_id="repo-1", owner_id="worker",
    )

    async def seed_legacy_operation(context):
        run = await context.load_run()
        await context.save_run(
            run.transition(CodingRunStatus.EXECUTING), expected_version=run.version
        )
        now = datetime.now(UTC)
        intent = await context.create_operation(CodingOperationRecord(
            "legacy-patch", _RUN_ID, "implement", CodingOperationKind.PATCH_APPLICATION,
            0, CodingOperationStatus.INTENT, "legacy-fingerprint", None, 0, now, now,
        ))
        await context.save_operation(
            intent.transition(CodingOperationStatus.STARTED, result={"legacy": True}),
            expected_version=intent.version,
        )

    async def scenario():
        await dispatcher.submit_approved(_RUN_ID, proposal, approval)
        await dispatcher.worker.run_with_lease(_RUN_ID, seed_legacy_operation)
        result = await dispatcher.run_once()
        assert result.task.status is QueueTaskStatus.PENDING
        assert dispatcher.store.load_run(_RUN_ID).status is CodingRunStatus.NEEDS_REVIEW
        assert await dispatcher.load_report(_RUN_ID) is None
        assert generator.calls == []
        assert (root / "src" / "app.py").read_text(encoding="utf-8") == "value = 1\n"
        assert len(dispatcher.store.list_operations(_RUN_ID)) == 1

    asyncio.run(scenario())


def test_review_report_uses_committed_changes_and_remains_readable_after_restart(tmp_path):
    root, proposal, approval, _, _, agent = make_harness(
        tmp_path,
        validation_args=(
            "-c", "from pathlib import Path; Path('src/app.py').write_text('external')",
        ),
    )
    (root / "src" / "app.py").write_bytes(b"value = 1\r\n")
    database = tmp_path / "coding.sqlite"
    dispatcher = create_sqlite_coding_dispatcher(
        database, agent, repository_id="repo-1", owner_id="first",
    )

    async def scenario():
        await dispatcher.submit_approved(_RUN_ID, proposal, approval)
        assert await dispatcher.load_report(_RUN_ID) is None
        result = await dispatcher.run_once()
        assert result.task.status is QueueTaskStatus.COMPLETED
        assert (root / "src" / "app.py").read_text() == "external"
        restarted = create_sqlite_coding_dispatcher(
            database, agent, repository_id="repo-1", owner_id="second",
        )
        report = await restarted.load_report(_RUN_ID)
        assert report == result.result
        review = report["review"]
        assert review["source"] == "operation_journal"
        assert review["task_rationale"]["implement"] == "Update the application"
        assert "-value = 1\n+value = 2\n" in review["patches"][0]["diff"]
        assert review["patches"][0]["normalized_pre_image"] is True
        assert "external" not in review["patches"][0]["diff"]
        assert review["patches"][1]["diff"].startswith("--- /dev/null\n+++ b/src/new.py\n")
        assert report["git_operations_performed"] is False

    asyncio.run(scenario())


@pytest.mark.parametrize("limit_bytes", [30_000, 60_000])
def test_review_report_excludes_unapplied_candidates_and_caps_complete_diffs(tmp_path, limit_bytes):
    generator = FakePatchGenerator({
        "implement": (
            FilePatch("src/app.py", "value = 1\n", "中" * 7_000),
            FilePatch("src/new.py", None, "é" * 10_000),
        ),
    })
    root, proposal, approval, _, _, agent = make_harness(tmp_path, generator=generator)
    agent.patch_applier = ScopedPatchApplier(
        agent.workspace, PatchApplicationPolicy(max_total_written_bytes=limit_bytes)
    )
    dispatcher = create_sqlite_coding_dispatcher(
        tmp_path / "coding.sqlite", agent, repository_id="repo-1", owner_id="worker",
    )

    async def scenario():
        await dispatcher.submit_approved(_RUN_ID, proposal, approval)
        result = await dispatcher.run_once()
        assert result.task.status is QueueTaskStatus.COMPLETED
        report = result.result
        review = report["review"]
        first = review["patches"][0]
        assert first["diff"].endswith("\n\\ No newline at end of file\n")
        assert review["diff_bytes"] == len(first["diff"].encode("utf-8"))
        assert review["diff_bytes"] <= review["diff_limit_bytes"] == 32_768
        if limit_bytes == 30_000:
            assert report["status"] == "failed"
            assert report["failure_stage"] == "task"
            assert len(review["patches"]) == 1
            assert not (root / "src" / "new.py").exists()
        else:
            assert report["status"] == "succeeded"
            assert len(review["patches"]) == 2
            assert review["patches"][1]["status"] == "omitted_diff_limit"
            assert "diff" not in review["patches"][1]
            assert (root / "src" / "new.py").exists()

    asyncio.run(scenario())


@pytest.mark.parametrize("interrupted_phase", [None, "automatic_repair_1", "repair_validation"])
def test_validation_failure_triggers_one_bounded_approved_scope_repair(
    tmp_path, monkeypatch, interrupted_phase,
):
    from agent_engineering.validation import ValidationPolicy, ValidationProfile, ValidationRunner

    class RepairGenerator:
        def __init__(self):
            self.calls = []

        def generate(self, task, *, approved_paths, file_contents):
            self.calls.append((task, approved_paths, dict(file_contents)))
            current = file_contents["src/app.py"]
            replacement = "value = 2" + chr(10) if len(self.calls) == 1 else "value = 3" + chr(10)
            return (FilePatch("src/app.py", current, replacement),)

    root, proposal, approval, _, _, agent = make_harness(tmp_path)
    generator = RepairGenerator()
    agent.patch_generator = generator
    agent.validation_runner = ValidationRunner(
        agent.workspace,
        ValidationPolicy((ValidationProfile(
            "pytest", sys.executable,
            (
                "-c",
                "from pathlib import Path; "
                "assert Path('src/app.py').read_text().strip() "
                "== 'value = 3'",
            ),
            retry_safe=True,
        ),)),
    )
    dispatcher = create_sqlite_coding_dispatcher(
        tmp_path / "coding.sqlite", agent, repository_id="repo-1", owner_id="worker",
        max_repair_attempts=1, retry_delay_seconds=0,
    )

    async def scenario():
        await dispatcher.submit_approved(_RUN_ID, proposal, approval)
        if interrupted_phase:
            save_run = dispatcher.store.save_run_fenced

            def interrupt_after_commit(record, lease, *, expected_version, now=None):
                saved = save_run(record, lease, expected_version=expected_version, now=now)
                if saved.phase == interrupted_phase:
                    raise RuntimeError("interrupted after repair phase commit")
                return saved

            with monkeypatch.context() as patch:
                patch.setattr(dispatcher.store, "save_run_fenced", interrupt_after_commit)
                interrupted = await dispatcher.run_once()
            assert interrupted.task.status is QueueTaskStatus.PENDING
            assert dispatcher.store.load_run(_RUN_ID).phase == interrupted_phase
            operations = dispatcher.store.list_operations(_RUN_ID)
            calls = list(generator.calls)
            content = (root / "src/app.py").read_bytes()
            reopened = create_sqlite_coding_dispatcher(
                tmp_path / "coding.sqlite", agent, repository_id="repo-1", owner_id="worker",
                max_repair_attempts=1, retry_delay_seconds=0,
            )
            outcome = await reopened.run_once()
            assert "interrupted repair requires human review" in outcome.error
            run = reopened.store.load_run(_RUN_ID)
            assert run.status is CodingRunStatus.NEEDS_REVIEW
            assert run.phase == "interrupted_repair"
            assert reopened.store.list_operations(_RUN_ID) == operations
            assert generator.calls == calls
            assert (root / "src/app.py").read_bytes() == content
            return

        result = await dispatcher.run_once()
        assert result.task.status is QueueTaskStatus.COMPLETED
        assert result.result["status"] == "succeeded", result.result
        assert result.result["failure_stage"] is None
        assert result.result["repair_attempts"] == [{
            "attempt": 1, "status": "passed", "patches_applied": 1,
            "validation_failure": None,
        }]
        assert (root / "src" / "app.py").read_text() == "value = 3" + chr(10)
        assert len(generator.calls) == 2
        repair_task = generator.calls[1][0]
        assert repair_task.task_id == "implement"
        assert "Structured failure evidence" in repair_task.description
        assert generator.calls[1][1] == ("src/app.py", "src/new.py")
        review = result.result["review"]
        assert review["verdict"] == "ready_for_human_acceptance"
        assert [item["status"] for item in review["patches"]] == ["included", "included"]
        assert "-value = 1" + chr(10) + "+value = 2" + chr(10) in review["patches"][0]["diff"]
        assert "-value = 2" + chr(10) + "+value = 3" + chr(10) in review["patches"][1]["diff"]
        validation_ops = [
            item for item in dispatcher.store.list_operations(_RUN_ID)
            if item.kind is CodingOperationKind.VALIDATION
        ]
        assert len(validation_ops) == 2
        assert [item.status for item in validation_ops] == [
            CodingOperationStatus.FAILED, CodingOperationStatus.SUCCEEDED,
        ]

    asyncio.run(scenario())


def test_validation_failure_does_not_repair_when_profile_is_not_retry_safe(tmp_path):
    class CountingGenerator:
        def __init__(self):
            self.calls = 0

        def generate(self, task, *, approved_paths, file_contents):
            self.calls += 1
            current = file_contents["src/app.py"]
            return (FilePatch("src/app.py", current, "value = 2\\n"),)

    root, proposal, approval, _, _, agent = make_harness(
        tmp_path, validation_args=("-c", "raise SystemExit(1)"),
    )
    generator = CountingGenerator()
    agent.patch_generator = generator
    dispatcher = create_sqlite_coding_dispatcher(
        tmp_path / "coding.sqlite", agent, repository_id="repo-1", owner_id="worker",
        max_repair_attempts=2,
    )

    async def scenario():
        await dispatcher.submit_approved(_RUN_ID, proposal, approval)
        result = await dispatcher.run_once()
        assert result.task.status is QueueTaskStatus.COMPLETED
        assert result.result["status"] == "failed"
        assert generator.calls == 1
        assert result.result["repair_attempts"] == [{
            "attempt": 1, "status": "skipped",
            "reason": "all approved validation profiles must be marked retry-safe",
        }]
        assert (root / "src" / "app.py").read_text() == "value = 2\\n"

    asyncio.run(scenario())
