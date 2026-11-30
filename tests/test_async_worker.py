from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agent_engineering.async_agent import AsyncAgent
from agent_engineering.async_tools import AsyncToolRegistry
from agent_engineering.checkpoint import (
    AgentRunState,
    RunStatus,
    SQLiteCheckpointStore,
    SQLiteFencedCheckpointStore,
)
from agent_engineering.models import Message
from agent_engineering.worker import (
    AsyncAgentWorker,
    SQLiteWorkerLeaseStore,
    WorkerLeaseLost,
    WorkerLeaseUnavailable,
)


def seed_run(database: Path, run_id: str = "async-worker-run") -> None:
    store = SQLiteCheckpointStore(database)
    store.save(
        AgentRunState(
            run_id=run_id,
            status=RunStatus.RUNNING,
            messages=(
                Message(role="system", content="system"),
                Message(role="user", content="continue"),
            ),
        )
    )


def make_agent(database: Path, provider) -> AsyncAgent:
    return AsyncAgent(
        provider=provider,
        tools=AsyncToolRegistry(),
        checkpoint_store=SQLiteFencedCheckpointStore(database),
    )


def test_async_agent_worker_heartbeats_and_fenced_resume(tmp_path: Path) -> None:
    database = tmp_path / "async-worker.db"
    seed_run(database)

    class SlowProvider:
        async def complete(self, messages, tools=()):
            await asyncio.sleep(0.09)
            return Message(role="assistant", content="completed")

    leases = SQLiteWorkerLeaseStore(database)
    worker = AsyncAgentWorker(
        make_agent(database, SlowProvider()),
        leases,
        owner_id="async-worker-a",
        lease_seconds=0.06,
        heartbeat_interval=0.01,
    )

    result = asyncio.run(worker.resume("async-worker-run"))

    assert result.output == "completed"
    state = SQLiteFencedCheckpointStore(database).load("async-worker-run")
    assert state is not None and state.status == RunStatus.COMPLETED
    next_lease = leases.acquire("async-worker-run", "async-worker-b", 10)
    assert next_lease is not None
    assert next_lease.fencing_token == 2


def test_async_agent_worker_lease_loss_preserves_running_checkpoint(tmp_path: Path) -> None:
    database = tmp_path / "async-worker-lost.db"
    seed_run(database)

    class SlowProvider:
        async def complete(self, messages, tools=()):
            await asyncio.sleep(0.06)
            return Message(role="assistant", content="must not commit")

    class LosingLeaseStore(SQLiteWorkerLeaseStore):
        def renew(self, lease, lease_seconds, *, now=None):
            return None

    worker = AsyncAgentWorker(
        make_agent(database, SlowProvider()),
        LosingLeaseStore(database),
        owner_id="async-worker-lost",
        lease_seconds=0.05,
        heartbeat_interval=0.01,
    )

    with pytest.raises(WorkerLeaseLost, match="lost lease"):
        asyncio.run(worker.resume("async-worker-run"))

    state = SQLiteFencedCheckpointStore(database).load("async-worker-run")
    assert state is not None and state.status == RunStatus.RUNNING
    assert [message.role for message in state.messages] == ["system", "user"]


def test_async_agent_worker_rejects_an_existing_lease(tmp_path: Path) -> None:
    database = tmp_path / "async-worker-busy.db"
    seed_run(database)
    leases = SQLiteWorkerLeaseStore(database)
    held = leases.acquire("async-worker-run", "owner", 30)
    assert held is not None

    class UnusedProvider:
        async def complete(self, messages, tools=()):
            pytest.fail("provider must not be called without a run lease")

    worker = AsyncAgentWorker(
        make_agent(database, UnusedProvider()),
        leases,
        owner_id="other-worker",
    )

    with pytest.raises(WorkerLeaseUnavailable, match="already leased"):
        asyncio.run(worker.resume("async-worker-run"))


def test_async_agent_worker_releases_lease_after_task_cancellation(tmp_path: Path) -> None:
    database = tmp_path / "async-worker-cancel.db"
    seed_run(database)
    entered = asyncio.Event()

    class BlockingProvider:
        async def complete(self, messages, tools=()):
            entered.set()
            await asyncio.Event().wait()
            return Message(role="assistant", content="unreachable")

    leases = SQLiteWorkerLeaseStore(database)
    worker = AsyncAgentWorker(
        make_agent(database, BlockingProvider()),
        leases,
        owner_id="async-worker-cancel",
        lease_seconds=30,
        heartbeat_interval=1,
    )

    async def run() -> None:
        task = asyncio.create_task(worker.resume("async-worker-run"))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())

    next_lease = leases.acquire("async-worker-run", "async-worker-next", 10)
    assert next_lease is not None
    assert next_lease.fencing_token == 2
    state = SQLiteFencedCheckpointStore(database).load("async-worker-run")
    assert state is not None and state.status == RunStatus.RUNNING
