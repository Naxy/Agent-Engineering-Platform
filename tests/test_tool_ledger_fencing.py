import asyncio
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from agent_engineering import (
    AsyncAgent,
    AsyncFunctionTool,
    AsyncToolRegistry,
    Message,
    SQLiteExecutionLedger,
    SQLiteFencedCheckpointStore,
    SQLiteWorkerLeaseStore,
    ToolCall,
    ToolExecutionContext,
    ToolExecutionRecord,
    ToolExecutionStatus,
    ToolOutcomeUnknown,
)
from agent_engineering.checkpoint import CheckpointLeaseRejected
from agent_engineering.execution import tool_ledger_worker_lease
from agent_engineering.worker import AsyncAgentWorker, WorkerLeaseLost


def test_sqlite_tool_ledger_checks_expiry_after_waiting_for_write_lock(tmp_path):
    database = tmp_path / "run.db"
    leases = SQLiteWorkerLeaseStore(database)
    ledger = SQLiteExecutionLedger(database)
    request = ToolExecutionRecord("run", "call", "key", "tool", ToolExecutionStatus.RUNNING)
    lease = leases.acquire("run", "old", 0.5)
    assert lease is not None
    with tool_ledger_worker_lease(str(database), lease):
        ledger.start(request)
    started = Event()

    def settle():
        with tool_ledger_worker_lease(str(database), lease):
            started.set()
            return ledger.succeed("key", "late")

    connection = sqlite3.connect(database)
    with ThreadPoolExecutor(max_workers=1) as executor:
        try:
            connection.execute("BEGIN IMMEDIATE")
            pending = executor.submit(settle)
            assert started.wait(2)
            time.sleep(max(0, lease.expires_at - time.time()) + 0.05)
        finally:
            connection.close()
        with pytest.raises(CheckpointLeaseRejected):
            pending.result(timeout=3)
    assert ledger.load("key").status == ToolExecutionStatus.RUNNING
    current = leases.acquire("run", "new", 10)
    assert current is not None
    with tool_ledger_worker_lease(str(database), lease):
        with pytest.raises(CheckpointLeaseRejected):
            ledger.start(request)
        with pytest.raises(CheckpointLeaseRejected):
            ledger.fail("key", "old owner")
    with tool_ledger_worker_lease(str(database), current):
        assert not ledger.start(request)[1]


def test_renewed_owner_and_competing_ledger_writes(tmp_path):
    database = tmp_path / "run.db"
    leases = SQLiteWorkerLeaseStore(database)
    ledger = SQLiteExecutionLedger(database)
    original = leases.acquire("run", "owner", 2)
    assert original is not None
    request = ToolExecutionRecord("run", "call", "key", "tool", ToolExecutionStatus.RUNNING)
    with tool_ledger_worker_lease(str(database), original):
        assert ledger.start(request)[1]
    renewed = leases.renew(original, 10)
    assert renewed is not None

    def settle(value):
        try:
            with tool_ledger_worker_lease(str(database), original):
                ledger.succeed("key", value)
            return True
        except RuntimeError:
            return False

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sum(executor.map(settle, ("evidence-a", "evidence-b"))) == 1
    assert ledger.load("key").status == ToolExecutionStatus.SUCCEEDED


@pytest.mark.parametrize("fail", [False, True])
def test_async_worker_cannot_finish_tool_ledger_after_takeover(tmp_path, fail):
    async def exercise():
        database = tmp_path / "run.db"
        leases = SQLiteWorkerLeaseStore(database)
        ledger = SQLiteExecutionLedger(database)
        started, released = asyncio.Event(), asyncio.Event()

        class Provider:
            async def complete(self, messages, tools=()):
                return Message("assistant", tool_calls=(ToolCall("call", "probe", {}),))

        async def probe():
            started.set()
            await released.wait()
            if fail:
                raise ValueError("late failure")
            return "late success"

        tools = AsyncToolRegistry()
        tools.register(AsyncFunctionTool("probe", "Test", {"type": "object"}, probe))
        agent = AsyncAgent(
            provider=Provider(), tools=tools,
            checkpoint_store=SQLiteFencedCheckpointStore(database), execution_ledger=ledger,
        )
        agent.initialize_run("test", run_id="run")
        old_worker = AsyncAgentWorker(agent, leases, owner_id="old", lease_seconds=3)
        task = asyncio.create_task(old_worker.resume("run"))
        await asyncio.wait_for(started.wait(), 3)
        old = leases.load("run")
        assert old is not None
        assert leases.release(old)
        replacement = AsyncAgentWorker(agent, leases, owner_id="new", lease_seconds=3)
        with pytest.raises(ToolOutcomeUnknown):
            await replacement.resume("run")
        released.set()
        with pytest.raises(WorkerLeaseLost):
            await asyncio.wait_for(task, 3)
        key = ToolExecutionContext.create("run", "call").idempotency_key
        assert ledger.load(key).status == ToolExecutionStatus.RUNNING

    asyncio.run(exercise())
