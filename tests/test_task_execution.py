from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_engineering.task_execution import (
    InMemoryTaskLeaseStore,
    SQLiteTaskLeaseStore,
    TaskExecutionContext,
    TaskExecutionEngine,
    TaskLeaseLost,
)
from agent_engineering.task_execution_store import SQLiteTaskExecutionStore
from agent_engineering.task_planning import (
    InMemoryTaskPlanStore,
    SQLiteTaskPlanStore,
    Task,
    TaskPlan,
    TaskStatus,
)
from agent_engineering.tracing import InMemoryTraceStore, SpanKind, SpanStatus


def make_plan() -> TaskPlan:
    return TaskPlan(
        plan_id="plan-exec",
        goal="Build and verify a service",
        tasks=(
            Task("design", "Design", "Design the service"),
            Task("build", "Build", "Build the service", dependencies=("design",)),
            Task("docs", "Docs", "Write docs", dependencies=("design",)),
        ),
    )


class RecordingExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, TaskExecutionContext]] = []

    def execute(self, task: Task, context: TaskExecutionContext) -> str:
        self.calls.append((task.task_id, context))
        return f"completed:{task.task_id}"


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_engine_executes_tasks_and_unlocks_dependents(store_kind, tmp_path) -> None:
    plan_store = (
        InMemoryTaskPlanStore()
        if store_kind == "memory"
        else SQLiteTaskPlanStore(tmp_path / "plans.db")
    )
    lease_store = (
        InMemoryTaskLeaseStore()
        if store_kind == "memory"
        else SQLiteTaskLeaseStore(tmp_path / "leases.db")
    )
    plan_store.save(make_plan())
    executor = RecordingExecutor()
    engine = TaskExecutionEngine(plan_store, lease_store, executor, lease_seconds=10)

    first = engine.claim_next("plan-exec", "worker-a", now=100)
    assert first is not None
    assert first.task.task_id == "design"
    result = engine.execute_claim(first, now=101)
    assert result.succeeded
    assert result.task.status == TaskStatus.COMPLETED
    assert result.plan.version == 3

    ready_ids = [task.task_id for task in plan_store.load("plan-exec").ready_tasks]
    assert ready_ids == ["build", "docs"]
    assert executor.calls[0][1].idempotency_key == "plan-exec:design"

    second = engine.claim_next("plan-exec", "worker-b", now=102)
    third = engine.claim_next("plan-exec", "worker-c", now=102)
    assert {second.task.task_id, third.task.task_id} == {"build", "docs"}
    engine.execute_claim(second, now=103)
    engine.execute_claim(third, now=103)
    assert plan_store.load("plan-exec").is_completed


def test_concurrent_workers_cannot_claim_the_same_ready_task() -> None:
    plans = InMemoryTaskPlanStore()
    plans.save(make_plan())
    leases = InMemoryTaskLeaseStore()
    engine = TaskExecutionEngine(plans, leases, RecordingExecutor(), lease_seconds=30)

    def claim(index: int):
        return engine.claim_next("plan-exec", f"worker-{index}", now=100)

    with ThreadPoolExecutor(max_workers=12) as pool:
        claims = list(pool.map(claim, range(12)))
    winners = [claim for claim in claims if claim is not None]
    assert len(winners) == 1
    assert winners[0].task.task_id == "design"


def test_expired_lease_recovers_running_task_and_fences_stale_worker() -> None:
    plans = InMemoryTaskPlanStore()
    plans.save(make_plan())
    leases = InMemoryTaskLeaseStore()
    executor = RecordingExecutor()
    first_engine = TaskExecutionEngine(plans, leases, executor, lease_seconds=5)
    second_engine = TaskExecutionEngine(plans, leases, executor, lease_seconds=5)

    old_claim = first_engine.claim_next("plan-exec", "worker-old", now=100)
    assert old_claim is not None
    assert plans.load("plan-exec")._get_task("design").status == TaskStatus.RUNNING

    new_claim = second_engine.claim_next("plan-exec", "worker-new", now=106)
    assert new_claim is not None
    assert new_claim.lease.fencing_token == old_claim.lease.fencing_token + 1
    with pytest.raises(TaskLeaseLost, match="no longer current"):
        first_engine.execute_claim(old_claim, now=106)

    completed = second_engine.execute_claim(new_claim, now=107)
    assert completed.succeeded
    assert completed.task.status == TaskStatus.COMPLETED


def test_executor_failure_marks_task_failed_and_blocks_dependents() -> None:
    class BrokenExecutor:
        def execute(self, task, context):
            raise RuntimeError("external service unavailable")

    plans = InMemoryTaskPlanStore()
    plans.save(make_plan())
    engine = TaskExecutionEngine(plans, InMemoryTaskLeaseStore(), BrokenExecutor())

    claim = engine.claim_next("plan-exec", "worker", now=100)
    result = engine.execute_claim(claim, now=101)
    assert not result.succeeded
    assert result.task.status == TaskStatus.FAILED
    assert "external service unavailable" in result.task.error
    assert [task.task_id for task in result.plan.blocked_tasks] == ["build", "docs"]


def test_sqlite_lease_survives_store_recreation_and_rejects_stale_owner(tmp_path) -> None:
    database = tmp_path / "leases.db"
    first = SQLiteTaskLeaseStore(database)
    lease = first.acquire("p", "t", "worker-a", 5, now=10)
    assert lease is not None

    second = SQLiteTaskLeaseStore(database)
    assert second.acquire("p", "t", "worker-b", 5, now=12) is None
    takeover = second.acquire("p", "t", "worker-b", 5, now=16)
    assert takeover is not None
    assert takeover.fencing_token == lease.fencing_token + 1
    assert not first.is_current(lease, now=16)
    assert first.release(lease) is False
    assert second.is_current(takeover, now=17)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_lease_store_rejects_non_finite_time(value: float) -> None:
    store = InMemoryTaskLeaseStore()
    with pytest.raises(ValueError, match="finite"):
        store.acquire("p", "t", "worker", 10, now=value)


def test_engine_renews_lease_and_rejects_invalid_configuration() -> None:
    plans = InMemoryTaskPlanStore()
    plans.save(make_plan())
    leases = InMemoryTaskLeaseStore()
    engine = TaskExecutionEngine(plans, leases, RecordingExecutor(), lease_seconds=5)
    claim = engine.claim_next("plan-exec", "worker", now=10)
    renewed = engine.renew(claim, now=14)
    assert renewed.lease.expires_at == 19
    assert leases.is_current(renewed.lease, now=18)
    with pytest.raises(TaskLeaseLost):
        engine.execute_claim(claim, now=15)
    with pytest.raises(ValueError, match="finite and positive"):
        TaskExecutionEngine(plans, leases, RecordingExecutor(), lease_seconds=float("inf"))


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_renewal_invalidates_old_lease_snapshot_without_releasing_new_lease(
    store_kind, tmp_path
) -> None:
    store = (
        InMemoryTaskLeaseStore()
        if store_kind == "memory"
        else SQLiteTaskLeaseStore(tmp_path / "leases.db")
    )
    original = store.acquire("plan", "task", "worker", 5, now=10)
    assert original is not None

    renewed = store.renew(original, 10, now=12)
    assert renewed is not None
    assert renewed.expires_at == 22

    # A renewed lease is a new immutable ownership snapshot. The previous
    # snapshot must not remain valid or mutate/release the renewed lease.
    assert not store.is_current(original, now=13)
    assert store.renew(original, 10, now=13) is None
    assert store.release(original) is False
    assert store.is_current(renewed, now=13)
    assert store.release(renewed) is True
    assert not store.is_current(renewed, now=13)


def test_automatic_heartbeat_keeps_long_running_sync_executor_alive() -> None:
    import time

    class SlowExecutor:
        def execute(self, task, context):
            time.sleep(0.28)
            return "finished after multiple lease periods"

    plans = InMemoryTaskPlanStore()
    plans.save(make_plan())
    leases = InMemoryTaskLeaseStore()
    engine = TaskExecutionEngine(
        plans,
        leases,
        SlowExecutor(),
        lease_seconds=0.12,
        heartbeat_interval=0.02,
    )

    claim = engine.claim_next("plan-exec", "worker")
    assert claim is not None
    result = engine.execute_claim(claim)

    assert result.succeeded
    assert result.task.result == "finished after multiple lease periods"
    assert result.task.status == TaskStatus.COMPLETED


def test_heartbeat_loss_prevents_stale_worker_from_committing_result() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    renewed = Event()
    inner = InMemoryTaskLeaseStore()

    class FailingRenewStore:
        def acquire(self, *args, **kwargs):
            return inner.acquire(*args, **kwargs)

        def renew(self, *args, **kwargs):
            renewed.set()
            return None

        def is_current(self, *args, **kwargs):
            return inner.is_current(*args, **kwargs)

        def release(self, *args, **kwargs):
            return inner.release(*args, **kwargs)

    class WaitingExecutor:
        def execute(self, task, context):
            assert renewed.wait(timeout=2)
            return "must not be committed"

    plans = InMemoryTaskPlanStore()
    plans.save(make_plan())
    engine = TaskExecutionEngine(
        plans,
        FailingRenewStore(),
        WaitingExecutor(),
        lease_seconds=0.3,
        heartbeat_interval=0.02,
    )
    claim = engine.claim_next("plan-exec", "worker")
    assert claim is not None

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(engine.execute_claim, claim)
        with pytest.raises(TaskLeaseLost, match="lost while executing"):
            future.result(timeout=3)

    task = plans.load("plan-exec")._get_task("design")
    assert task.status == TaskStatus.RUNNING
    assert task.result is None


def test_heartbeat_configuration_must_be_shorter_than_lease() -> None:
    plans = InMemoryTaskPlanStore()
    with pytest.raises(ValueError, match="heartbeat_interval"):
        TaskExecutionEngine(
            plans,
            InMemoryTaskLeaseStore(),
            RecordingExecutor(),
            lease_seconds=10,
            heartbeat_interval=10,
        )



def test_transactional_store_atomically_claims_and_finalizes_task(tmp_path) -> None:
    database = tmp_path / "execution.db"
    store = SQLiteTaskExecutionStore(database)
    store.save(make_plan())
    engine = TaskExecutionEngine(store, store, RecordingExecutor(), lease_seconds=10)

    claim = engine.claim_next("plan-exec", "worker-a", now=100)
    assert claim is not None
    assert claim.task.task_id == "design"
    assert store.load("plan-exec")._get_task("design").status == TaskStatus.RUNNING

    result = engine.execute_claim(claim, now=101)
    assert result.succeeded
    assert result.task.status == TaskStatus.COMPLETED
    assert result.plan.version == 3
    assert not store.is_current(claim.lease, now=101)


def test_transactional_store_recovers_expired_claim_and_fences_stale_finalizer(
    tmp_path,
) -> None:
    database = tmp_path / "execution-recovery.db"
    first_store = SQLiteTaskExecutionStore(database)
    first_store.save(make_plan())
    first_engine = TaskExecutionEngine(
        first_store, first_store, RecordingExecutor(), lease_seconds=5
    )
    old_claim = first_engine.claim_next("plan-exec", "worker-old", now=100)
    assert old_claim is not None

    # A new process/store instance takes over after the old lease expires.
    recovered_store = SQLiteTaskExecutionStore(database)
    recovered_engine = TaskExecutionEngine(
        recovered_store, recovered_store, RecordingExecutor(), lease_seconds=5
    )
    new_claim = recovered_engine.claim_next("plan-exec", "worker-new", now=106)
    assert new_claim is not None
    assert new_claim.lease.fencing_token == old_claim.lease.fencing_token + 1

    with pytest.raises(TaskLeaseLost, match="no longer current"):
        first_engine.execute_claim(old_claim, now=107)
    with pytest.raises(TaskLeaseLost, match="no longer current"):
        recovered_store.finalize_task(
            old_claim.lease, result="stale result", now=107
        )

    # The stale worker cannot overwrite the RUNNING state owned by the new worker.
    assert (
        recovered_store.load("plan-exec")._get_task("design").status
        == TaskStatus.RUNNING
    )
    completed = recovered_engine.execute_claim(new_claim, now=108)
    assert completed.succeeded
    assert completed.task.status == TaskStatus.COMPLETED


def test_transactional_store_claims_one_task_across_concurrent_workers(tmp_path) -> None:
    store = SQLiteTaskExecutionStore(tmp_path / "concurrent-execution.db")
    store.save(make_plan())
    engines = [
        TaskExecutionEngine(store, store, RecordingExecutor(), lease_seconds=30)
        for _ in range(10)
    ]

    with ThreadPoolExecutor(max_workers=10) as pool:
        claims = list(
            pool.map(
                lambda pair: pair[1].claim_next(
                    "plan-exec", f"worker-{pair[0]}", now=100
                ),
                enumerate(engines),
            )
        )

    winners = [claim for claim in claims if claim is not None]
    assert len(winners) == 1
    assert winners[0].task.task_id == "design"



def test_transactional_store_preserves_fencing_counter_after_release(tmp_path) -> None:
    store = SQLiteTaskExecutionStore(tmp_path / "fencing-counter.db")
    first = store.acquire("plan", "task", "worker-a", 10, now=100)
    assert first is not None
    assert store.release(first) is True

    second = store.acquire("plan", "task", "worker-b", 10, now=101)
    assert second is not None
    assert second.fencing_token == first.fencing_token + 1



def test_task_execution_emits_trace_with_worker_and_fencing_metadata() -> None:
    plans = InMemoryTaskPlanStore()
    plans.save(make_plan())
    trace_store = InMemoryTraceStore()
    engine = TaskExecutionEngine(
        plans,
        InMemoryTaskLeaseStore(),
        RecordingExecutor(),
        trace_store=trace_store,
    )

    claim = engine.claim_next("plan-exec", "worker-trace", now=100)
    assert claim is not None
    result = engine.execute_claim(claim, now=101)

    spans = trace_store.get_trace("plan-exec")
    assert len(spans) == 1
    span = spans[0]
    assert span.kind == SpanKind.TASK
    assert span.name == "task.execute"
    assert span.status == SpanStatus.OK
    assert span.ended_at is not None
    assert dict(span.attributes) == {
        "fencing_token": claim.lease.fencing_token,
        "plan_id": "plan-exec",
        "task_id": "design",
        "task_status": "completed",
        "worker_id": "worker-trace",
    }
    assert result.succeeded


def test_task_trace_store_failure_does_not_change_execution() -> None:
    class BrokenTraceStore:
        def append(self, span):
            raise OSError("trace database unavailable")

        def get_trace(self, trace_id):
            return ()

    plans = InMemoryTaskPlanStore()
    plans.save(make_plan())
    engine = TaskExecutionEngine(
        plans,
        InMemoryTaskLeaseStore(),
        RecordingExecutor(),
        trace_store=BrokenTraceStore(),
    )
    claim = engine.claim_next("plan-exec", "worker-trace", now=100)
    assert claim is not None

    result = engine.execute_claim(claim, now=101)

    assert result.succeeded
    assert result.task.status == TaskStatus.COMPLETED
