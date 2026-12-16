from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from agent_engineering.coding_plan import CodingTaskRequest
from agent_engineering.coding_run_dispatcher import DurableCodingRunDispatcher
from agent_engineering.coding_run_store import (
    CodingRunStoreConflict,
    SQLiteCodingRunStore,
)
from agent_engineering.coding_run_worker import (
    AsyncCodingRunWorker,
    CodingRunExecutionContext,
)
from agent_engineering.durable_coding import (
    CodingOperationKind,
    CodingOperationRecord,
    CodingOperationStatus,
    CodingRunRecord,
    CodingRunStatus,
)
from agent_engineering.queue import (
    InMemoryRunQueue,
    InterventionConflict,
    QueueTaskStatus,
    SQLiteRunQueue,
)
from agent_engineering.worker import (
    SQLiteWorkerLeaseStore,
    WorkerLeaseLost,
    WorkerLeaseUnavailable,
)

NOW = datetime.now(UTC)


def make_run(run_id: str = "coding-run") -> CodingRunRecord:
    request = CodingTaskRequest("repo-1", "Implement a feature", "Bounded context")
    return CodingRunRecord(
        run_id=run_id,
        repository_id="repo-1",
        request=request,
        proposal=None,
        approval=None,
        status=CodingRunStatus.QUEUED,
        phase="queued",
        version=0,
        created_at=NOW,
        updated_at=NOW,
    )


def build_worker(tmp_path, handler, *, lease_seconds=1.0, heartbeat_interval=0.1):
    database = tmp_path / "coding-worker.sqlite"
    store = SQLiteCodingRunStore(database)
    leases = SQLiteWorkerLeaseStore(database)
    worker = AsyncCodingRunWorker(
        store=store,
        lease_store=leases,
        handler=handler,
        owner_id="coding-worker-a",
        lease_seconds=lease_seconds,
        heartbeat_interval=heartbeat_interval,
    )
    return database, store, leases, worker


def test_worker_persists_run_updates_with_current_fenced_lease(tmp_path):
    class Handler:
        async def execute(self, context: CodingRunExecutionContext):
            current = await context.load_run()
            assert current is not None
            updated = current.transition(
                CodingRunStatus.PREPARING, now=datetime.now(UTC)
            )
            return await context.save_run(updated, expected_version=current.version)

    async def scenario():
        _, store, _, worker = build_worker(tmp_path, Handler())
        initial = make_run()
        store.create_run(initial)

        result = await worker.run(initial.run_id)

        assert result.status == CodingRunStatus.PREPARING
        assert result.version == 1
        assert store.load_run(initial.run_id) == result

    asyncio.run(scenario())


def test_worker_heartbeats_during_long_handler_and_uses_renewed_lease(tmp_path):
    class Handler:
        async def execute(self, context: CodingRunExecutionContext):
            await asyncio.sleep(0.65)
            current = await context.load_run()
            assert current is not None
            updated = current.transition(
                CodingRunStatus.PREPARING, now=datetime.now(UTC)
            )
            return await context.save_run(updated, expected_version=current.version)

    async def scenario():
        _, store, leases, worker = build_worker(
            tmp_path, Handler(), lease_seconds=0.5, heartbeat_interval=0.05
        )
        initial = make_run()
        store.create_run(initial)

        result = await worker.run(initial.run_id)

        assert result.version == 1
        next_lease = await asyncio.to_thread(
            leases.acquire, initial.run_id, "next-worker", 1
        )
        assert next_lease is not None
        assert next_lease.fencing_token == 2

    asyncio.run(scenario())


def test_worker_rejects_competing_owner_without_invoking_handler(tmp_path):
    class Handler:
        async def execute(self, context):
            pytest.fail("handler must not run while another owner holds the lease")

    async def scenario():
        _, store, leases, worker = build_worker(tmp_path, Handler())
        initial = make_run()
        store.create_run(initial)
        held = leases.acquire(initial.run_id, "other-worker", 10)
        assert held is not None

        with pytest.raises(WorkerLeaseUnavailable, match="already leased"):
            await worker.run(initial.run_id)

    asyncio.run(scenario())


def test_worker_lease_loss_prevents_fenced_run_update(tmp_path):
    class LosingLeaseStore(SQLiteWorkerLeaseStore):
        def renew(self, lease, lease_seconds, *, now=None):
            return None

    class Handler:
        async def execute(self, context):
            await asyncio.sleep(0.06)
            current = await context.load_run()
            assert current is not None
            updated = current.transition(
                CodingRunStatus.PREPARING, now=datetime.now(UTC)
            )
            await context.save_run(updated, expected_version=current.version)

    async def scenario():
        database = tmp_path / "coding-worker-lost.sqlite"
        store = SQLiteCodingRunStore(database)
        leases = LosingLeaseStore(database)
        initial = make_run()
        store.create_run(initial)
        worker = AsyncCodingRunWorker(
            store=store,
            lease_store=leases,
            handler=Handler(),
            owner_id="coding-worker-lost",
            lease_seconds=0.05,
            heartbeat_interval=0.01,
        )

        with pytest.raises(WorkerLeaseLost, match="lost lease"):
            await worker.run(initial.run_id)

        assert store.load_run(initial.run_id) == initial

    asyncio.run(scenario())


def test_worker_cancellation_releases_run_lease(tmp_path):
    entered = asyncio.Event()

    class Handler:
        async def execute(self, context):
            entered.set()
            await asyncio.Event().wait()

    async def scenario():
        _, store, leases, worker = build_worker(
            tmp_path, Handler(), lease_seconds=2, heartbeat_interval=0.2
        )
        initial = make_run()
        store.create_run(initial)
        running = asyncio.create_task(worker.run(initial.run_id))
        await entered.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

        next_lease = await asyncio.to_thread(
            leases.acquire, initial.run_id, "after-cancel", 1
        )
        assert next_lease is not None
        assert next_lease.fencing_token == 2

    asyncio.run(scenario())


async def persist_report(context, *, operation_id, sequence, result):
    now = datetime.now(UTC)
    intent = await context.create_operation(CodingOperationRecord(
        operation_id=operation_id,
        run_id=context.run_id,
        task_id=None,
        kind=CodingOperationKind.FINAL_REPORT,
        sequence=sequence,
        status=CodingOperationStatus.INTENT,
        input_fingerprint="test-report",
        result_json=None,
        version=0,
        created_at=now,
        updated_at=now,
    ))
    started = await context.save_operation(
        intent.transition(CodingOperationStatus.STARTED), expected_version=intent.version
    )
    return await context.save_operation(
        started.transition(CodingOperationStatus.SUCCEEDED, result=result),
        expected_version=started.version,
    )


def test_dispatcher_persists_run_before_queueing_and_completes_it(tmp_path):
    class Handler:
        async def execute(self, context):
            current = await context.load_run()
            assert current is not None
            updated = current.transition(CodingRunStatus.FAILED)
            await persist_report(
                context, operation_id="final", sequence=0, result={"reason": "preflight failure"}
            )
            await context.save_run(updated, expected_version=current.version)
            return "reported"

    async def scenario():
        database, store, _, worker = build_worker(tmp_path, Handler())
        queue = SQLiteRunQueue(database)
        dispatcher = DurableCodingRunDispatcher(
            queue=queue,
            store=store,
            worker=worker,
            owner_id="coding-dispatcher",
            queue_lease_seconds=1,
            retry_delay_seconds=0,
        )
        record = make_run()

        submitted = await dispatcher.submit(record)
        assert submitted.status == QueueTaskStatus.PENDING
        assert store.load_run(record.run_id) == record

        outcome = await dispatcher.run_once()

        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.COMPLETED
        assert outcome.result == "reported"
        assert store.load_run(record.run_id).status == CodingRunStatus.FAILED
        reloaded_queue = SQLiteRunQueue(database)
        persisted_task = reloaded_queue.load(record.run_id)
        assert persisted_task is not None
        assert persisted_task.status == QueueTaskStatus.COMPLETED

    asyncio.run(scenario())


@pytest.mark.parametrize("missing", ["terminal run", "final report"])
def test_dispatcher_retries_when_completion_evidence_is_missing(tmp_path, missing):
    class Handler:
        async def execute(self, context):
            if missing == "terminal run":
                await persist_report(
                    context, operation_id="final", sequence=0, result={"premature": True}
                )
            else:
                current = await context.load_run()
                await context.save_run(
                    current.transition(CodingRunStatus.FAILED), expected_version=current.version
                )
            return "returned"

    async def scenario():
        database, store, _, worker = build_worker(tmp_path, Handler())
        dispatcher = DurableCodingRunDispatcher(
            queue=SQLiteRunQueue(database), store=store, worker=worker,
            owner_id="coding-dispatcher", retry_delay_seconds=0,
        )
        await dispatcher.submit(make_run())
        result = await dispatcher.run_once()
        assert result.task.status is QueueTaskStatus.PENDING
        assert result.result is None
        assert missing in result.error

    asyncio.run(scenario())


def test_dispatcher_retries_handler_failure_with_bounded_queue_attempts(tmp_path):
    class Handler:
        async def execute(self, context):
            raise RuntimeError("recoverable worker interruption")

    async def scenario():
        _, store, _, worker = build_worker(tmp_path, Handler())
        queue = InMemoryRunQueue()
        dispatcher = DurableCodingRunDispatcher(
            queue=queue,
            store=store,
            worker=worker,
            owner_id="coding-dispatcher",
            queue_lease_seconds=1,
            retry_delay_seconds=0,
        )
        record = make_run()
        await dispatcher.submit(record, max_attempts=2)

        first = await dispatcher.run_once()
        assert first is not None
        assert first.task.status == QueueTaskStatus.PENDING
        assert "RuntimeError" in (first.error or "")

        second = await dispatcher.run_once()
        assert second is not None
        assert second.task.status == QueueTaskStatus.DEAD
        assert "RuntimeError" in (second.error or "")
        assert store.load_run(record.run_id) == record

    asyncio.run(scenario())


def test_dispatcher_does_not_recreate_conflicting_run_payload(tmp_path):
    class Handler:
        async def execute(self, context):
            return None

    async def scenario():
        _, store, _, worker = build_worker(tmp_path, Handler())
        queue = InMemoryRunQueue()
        dispatcher = DurableCodingRunDispatcher(
            queue=queue,
            store=store,
            worker=worker,
            owner_id="coding-dispatcher",
        )
        original = make_run()
        await dispatcher.submit(original)
        conflicting = make_run()
        conflicting = CodingRunRecord(
            run_id=conflicting.run_id,
            repository_id=conflicting.repository_id,
            request=CodingTaskRequest("repo-1", "Different goal", "Bounded context"),
            proposal=None,
            approval=None,
            status=CodingRunStatus.QUEUED,
            phase="queued",
            version=0,
            created_at=NOW,
            updated_at=NOW,
        )

        with pytest.raises(CodingRunStoreConflict):
            await dispatcher.submit(conflicting)

        assert queue.load(original.run_id).status == QueueTaskStatus.PENDING

    asyncio.run(scenario())


def test_dispatcher_cancels_pending_run_before_worker_claim(tmp_path):
    class Handler:
        async def execute(self, context):
            pytest.fail("cancelled pending run must never execute")

    async def scenario():
        database, store, _, worker = build_worker(tmp_path, Handler())
        queue = SQLiteRunQueue(database)
        dispatcher = DurableCodingRunDispatcher(
            queue=queue, store=store, worker=worker, owner_id="coding-dispatcher",
        )
        record = make_run("cancel-pending")
        await dispatcher.submit(record)
        intervention = await dispatcher.request_cancellation(
            record.run_id, actor="operator",
        )
        assert intervention.decision == "cancelled"
        assert store.load_run(record.run_id).status is CodingRunStatus.CANCELLED
        assert queue.load(record.run_id).status is QueueTaskStatus.DEAD
        assert (await dispatcher.run_once()) is None

    asyncio.run(scenario())


def test_dispatcher_stops_claimed_run_at_next_safe_boundary(tmp_path):
    entered = asyncio.Event()

    class Handler:
        async def execute(self, context):
            current = await context.load_run()
            assert current is not None
            prepared = current.transition(CodingRunStatus.PREPARING)
            await context.save_run(prepared, expected_version=current.version)
            entered.set()
            await asyncio.sleep(0.05)
            context.ensure_current()
            pytest.fail("cancellation guard must stop execution")

    async def scenario():
        database, store, _, worker = build_worker(
            tmp_path, Handler(), lease_seconds=2, heartbeat_interval=0.2,
        )
        queue = SQLiteRunQueue(database)
        dispatcher = DurableCodingRunDispatcher(
            queue=queue, store=store, worker=worker, owner_id="coding-dispatcher",
        )
        record = make_run("cancel-claimed")
        await dispatcher.submit(record)
        running = asyncio.create_task(dispatcher.run_once())
        await entered.wait()
        request = await dispatcher.request_cancellation(
            record.run_id, actor="operator",
        )
        assert request.decision is None
        outcome = await running
        assert outcome is not None
        assert outcome.task.status is QueueTaskStatus.DEAD
        assert store.load_run(record.run_id).status is CodingRunStatus.CANCELLED
        history = queue.intervention_history(record.run_id)
        assert len(history) == 1
        assert history[0].decision == "cancelled"

    asyncio.run(scenario())


def test_dispatcher_rejects_cancellation_after_durable_terminal_state(tmp_path):
    class Handler:
        async def execute(self, context):
            pytest.fail("terminal run must not be dispatched")

    async def scenario():
        database, store, _, worker = build_worker(tmp_path, Handler())
        queue = SQLiteRunQueue(database)
        dispatcher = DurableCodingRunDispatcher(
            queue=queue, store=store, worker=worker, owner_id="coding-dispatcher",
        )
        record = make_run("already-failed")
        await dispatcher.submit(record)

        async def fail_run(context):
            current = await context.load_run()
            assert current is not None
            await context.save_run(
                current.transition(CodingRunStatus.FAILED),
                expected_version=current.version,
            )

        await worker.run_with_lease(record.run_id, fail_run)
        with pytest.raises(InterventionConflict, match="terminal"):
            await dispatcher.request_cancellation(record.run_id, actor="operator")
        assert queue.active_intervention(record.run_id) is None

    asyncio.run(scenario())
