import asyncio
import json
import time

from agent_engineering import (
    AsyncAgent,
    AsyncAgentWorker,
    AsyncRunDispatcher,
    AsyncToolRegistry,
    Message,
    SQLiteWorkerLeaseStore,
)
from agent_engineering.run_host_json import RunHostJsonAdapter


def call(adapter, method, *, actor="alice", permissions=None, **params):
    frame = {
        "principal": {
            "actor": actor, "permissions": [method] if permissions is None else permissions,
        },
        "request": {"version": 1, "id": "call", "method": method, "params": params},
    }
    return json.loads(adapter.handle(json.dumps(frame).encode()))


def dispatcher_for(host, database, provider):
    agent = AsyncAgent(
        provider=provider, tools=AsyncToolRegistry(), checkpoint_store=host.checkpoints,
    )
    worker = AsyncAgentWorker(agent, SQLiteWorkerLeaseStore(database))
    return AsyncRunDispatcher(
        queue=host.queue, agent=agent, worker=worker, owner_id="test-host",
        enable_interventions=True,
    )


def test_scoped_submit_and_result_survive_separate_host_process_state(tmp_path):
    database = tmp_path / "durable.db"
    host = RunHostJsonAdapter(database)
    submitted = call(host, "submit", run_id="run-1", input="你好")
    assert submitted["result"]["status"] == "pending"
    assert call(host, "submit", run_id="run-1", input="你好") == submitted
    assert call(host, "submit", run_id="run-1", input="different")["error"] == "conflict"
    assert call(host, "status", run_id="run-1", actor="bob")["error"] == "not_found"
    assert call(host, "cancel", run_id="run-1", permissions=["status"])["error"] == "forbidden"
    assert call(host, "submit", run_id="bad/path", input="example")["error"] == "invalid_params"
    assert call(host, "result", run_id="run-1")["result"] is None

    class Provider:
        async def complete(self, messages, tools=()):
            return Message("assistant", messages[-1].content + "！")

    restarted = RunHostJsonAdapter(database)
    outcome = asyncio.run(dispatcher_for(restarted, database, Provider()).run_once())
    assert outcome.agent_result is not None
    assert call(host, "status", run_id="run-1")["result"]["status"] == "completed"
    assert call(host, "result", run_id="run-1")["result"] == {"run_id": "run-1", "output": "你好！"}
    assert call(host, "cancel", run_id="run-1")["error"] == "conflict"


def test_cancel_pending_is_idempotent_and_never_claimed(tmp_path):
    host = RunHostJsonAdapter(tmp_path / "durable.db")
    call(host, "submit", run_id="cancel-me", input="discard")
    cancelled = call(host, "cancel", run_id="cancel-me")
    assert cancelled["result"]["status"] == "cancelled"
    assert call(host, "cancel", run_id="cancel-me") == cancelled
    assert call(host, "result", run_id="cancel-me")["error"] == "conflict"
    assert host.queue.claim("worker", 10) is None


def test_cancel_claimed_stops_at_safe_boundary(tmp_path):
    async def scenario():
        database = tmp_path / "durable.db"
        host = RunHostJsonAdapter(database)
        entered = asyncio.Event()
        release = asyncio.Event()

        class Provider:
            async def complete(self, messages, tools=()):
                entered.set()
                await release.wait()
                return Message("assistant", "completed call")

        dispatcher = dispatcher_for(host, database, Provider())
        call(host, "submit", run_id="running", input="go")
        running = asyncio.create_task(dispatcher.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3)
        assert call(host, "cancel", run_id="running")["result"]["status"] == "cancelling"
        release.set()
        outcome = await asyncio.wait_for(running, timeout=3)
        assert outcome.task.last_error == "RunCancelledError"
        assert outcome.agent_result is None
        assert call(host, "status", run_id="running")["result"]["status"] == "cancelled"
        assert await dispatcher.run_once() is None

    asyncio.run(scenario())


def test_worker_reclaim_finalizes_expired_cancellation(tmp_path):
    host = RunHostJsonAdapter(tmp_path / "durable.db")
    call(host, "submit", run_id="abandoned", input="go")
    lease = host.queue.claim("abandoned", 5, now=time.time())
    assert call(host, "cancel", run_id="abandoned")["result"]["status"] == "cancelling"
    assert host.queue.claim("second", 5, now=lease.lease_expires_at + 1) is None
    assert call(host, "status", run_id="abandoned")["result"]["status"] == "cancelled"
