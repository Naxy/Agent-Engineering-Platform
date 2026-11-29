from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from agent_engineering.agent import Agent
from agent_engineering.checkpoint import AgentRunState, InMemoryCheckpointStore, RunStatus
from agent_engineering.models import Message
from agent_engineering.tools import ToolRegistry
from agent_engineering.tracing import InMemoryTraceStore, SpanKind, SpanStatus
from agent_engineering.worker import (
    AgentWorker,
    InMemoryWorkerLeaseStore,
    SQLiteWorkerLeaseStore,
    WorkerLeaseLost,
    WorkerLeaseUnavailable,
)


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_lease_excludes_active_worker_and_increments_fencing_token(
    store_kind: str, tmp_path: Any
) -> None:
    store = (
        InMemoryWorkerLeaseStore()
        if store_kind == "memory"
        else SQLiteWorkerLeaseStore(tmp_path / "leases.db")
    )

    first = store.acquire("run-1", "worker-a", 10, now=100)
    assert first is not None
    assert first.fencing_token == 1
    assert store.acquire("run-1", "worker-b", 10, now=101) is None

    renewed = store.renew(first, 10, now=102)
    assert renewed is not None
    assert renewed.expires_at == 112
    assert store.release(renewed)

    second = store.acquire("run-1", "worker-b", 10, now=103)
    assert second is not None
    assert second.fencing_token == 2
    assert not store.release(renewed)


def test_expired_lease_can_be_taken_over_but_old_owner_cannot_renew() -> None:
    store = InMemoryWorkerLeaseStore()
    old = store.acquire("run-expired", "worker-old", 5, now=10)
    assert old is not None

    new = store.acquire("run-expired", "worker-new", 5, now=16)
    assert new is not None
    assert new.fencing_token == old.fencing_token + 1
    assert store.renew(old, 5, now=16) is None
    assert not store.release(old)


def test_sqlite_lease_survives_store_recreation(tmp_path: Any) -> None:
    database = tmp_path / "worker-leases.db"
    first_store = SQLiteWorkerLeaseStore(database)
    lease = first_store.acquire("run-persist", "worker-a", 20, now=50)
    assert lease is not None

    second_store = SQLiteWorkerLeaseStore(database)
    assert second_store.load("run-persist") == lease
    assert second_store.acquire("run-persist", "worker-b", 20, now=51) is None


def test_agent_worker_heartbeats_and_releases_lease() -> None:
    store = InMemoryWorkerLeaseStore()

    class SlowAgent:
        def resume(self, run_id: str, *, run_guard=None) -> str:
            time.sleep(0.09)
            if run_guard is not None:
                run_guard()
            return f"resumed:{run_id}"

    worker = AgentWorker(
        SlowAgent(),
        store,
        owner_id="worker-a",
        lease_seconds=0.06,
        heartbeat_interval=0.015,
    )
    assert worker.resume("run-heartbeat") == "resumed:run-heartbeat"

    next_lease = store.acquire("run-heartbeat", "worker-b", 1)
    assert next_lease is not None
    assert next_lease.fencing_token == 2


def test_agent_worker_rejects_run_owned_by_another_worker() -> None:
    store = InMemoryWorkerLeaseStore()
    held = store.acquire("run-busy", "worker-a", 10)
    assert held is not None

    class UnusedAgent:
        def resume(self, run_id: str) -> str:
            pytest.fail("Agent must not be called without a lease")

    worker = AgentWorker(UnusedAgent(), store, owner_id="worker-b")
    with pytest.raises(WorkerLeaseUnavailable, match="already leased"):
        worker.resume("run-busy")


def test_agent_worker_reports_lost_lease() -> None:
    class LosingLeaseStore(InMemoryWorkerLeaseStore):
        def renew(self, lease, lease_seconds, *, now=None):
            return None

    class SlowAgent:
        def resume(self, run_id: str, *, run_guard=None) -> str:
            time.sleep(0.06)
            if run_guard is not None:
                run_guard()
            return "finished"

    worker = AgentWorker(
        SlowAgent(),
        LosingLeaseStore(),
        owner_id="worker-lost",
        lease_seconds=0.04,
        heartbeat_interval=0.01,
    )
    with pytest.raises(WorkerLeaseLost, match="lost lease"):
        worker.resume("run-lost")



def test_agent_preserves_running_checkpoint_when_lease_lost_during_model_call() -> None:
    class LosingLeaseStore(InMemoryWorkerLeaseStore):
        def renew(self, lease, lease_seconds, *, now=None):
            return None

    class SlowProvider:
        def complete(self, messages, tools=()):
            time.sleep(0.06)
            return Message(role="assistant", content="done")

    checkpoints = InMemoryCheckpointStore()
    checkpoints.save(
        AgentRunState(
            run_id="run-guarded",
            status=RunStatus.RUNNING,
            messages=(
                Message(role="system", content="Be helpful"),
                Message(role="user", content="Continue"),
            ),
        )
    )
    agent = Agent(
        provider=SlowProvider(),
        tools=ToolRegistry(),
        checkpoint_store=checkpoints,
    )
    worker = AgentWorker(
        agent,
        LosingLeaseStore(),
        owner_id="worker-guarded",
        lease_seconds=0.04,
        heartbeat_interval=0.01,
    )

    with pytest.raises(WorkerLeaseLost, match="lost lease"):
        worker.resume("run-guarded")

    saved = checkpoints.load("run-guarded")
    assert saved is not None
    assert saved.status == RunStatus.RUNNING
    assert saved.messages[-1].role == "user"



def test_sqlite_concurrent_acquire_has_single_winner(tmp_path: Any) -> None:
    store = SQLiteWorkerLeaseStore(tmp_path / "concurrent-leases.db")

    def acquire(index: int):
        return store.acquire("run-race", f"worker-{index}", 30)

    with ThreadPoolExecutor(max_workers=8) as executor:
        leases = list(executor.map(acquire, range(8)))

    winners = [lease for lease in leases if lease is not None]
    assert len(winners) == 1
    assert winners[0].fencing_token == 1



def test_agent_worker_emits_run_correlated_trace_span() -> None:
    class SimpleAgent:
        def resume(self, run_id: str, *, run_guard=None) -> str:
            if run_guard is not None:
                run_guard()
            return f"resumed:{run_id}"

    trace_store = InMemoryTraceStore()
    worker = AgentWorker(
        SimpleAgent(),
        InMemoryWorkerLeaseStore(),
        owner_id="worker-observed",
        trace_store=trace_store,
    )

    assert worker.resume("run-observed") == "resumed:run-observed"

    spans = trace_store.get_trace("run-observed")
    assert len(spans) == 1
    span = spans[0]
    assert span.name == "worker.resume"
    assert span.kind == SpanKind.INTERNAL
    assert span.status == SpanStatus.OK
    assert span.ended_at is not None
    assert dict(span.attributes) == {
        "fencing_token": 1,
        "run_id": "run-observed",
        "worker_id": "worker-observed",
    }


def test_worker_trace_store_failure_does_not_change_resume() -> None:
    class BrokenTraceStore:
        def append(self, span):
            raise OSError("trace database unavailable")

        def get_trace(self, trace_id):
            return ()

    class SimpleAgent:
        def resume(self, run_id: str, *, run_guard=None) -> str:
            return f"resumed:{run_id}"

    worker = AgentWorker(
        SimpleAgent(),
        InMemoryWorkerLeaseStore(),
        owner_id="worker-observed",
        trace_store=BrokenTraceStore(),
    )

    assert worker.resume("run-observed") == "resumed:run-observed"
