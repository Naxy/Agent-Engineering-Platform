from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

from agent_engineering.async_agent import AsyncAgent
from agent_engineering.async_dispatcher import AsyncRunDispatcher
from agent_engineering.async_tools import AsyncToolRegistry
from agent_engineering.checkpoint import (
    RunStatus,
    SQLiteFencedCheckpointStore,
)
from agent_engineering.models import Message
from agent_engineering.queue import QueueTaskStatus, SQLiteRunQueue
from agent_engineering.worker import (
    AsyncAgentWorker,
    SQLiteWorkerLeaseStore,
    WorkerLeaseUnavailable,
)


class AsyncFinalProvider:
    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, messages, tools=()):
        self.calls += 1
        await asyncio.sleep(0)
        return Message(role="assistant", content="async queued answer")


def build_dispatcher(database: Path, provider: Any | None = None):
    selected_provider = provider or AsyncFinalProvider()
    checkpoints = SQLiteFencedCheckpointStore(database)
    agent = AsyncAgent(
        provider=selected_provider,
        tools=AsyncToolRegistry(),
        checkpoint_store=checkpoints,
    )
    worker = AsyncAgentWorker(
        agent,
        SQLiteWorkerLeaseStore(database),
        owner_id="async-agent-worker",
        lease_seconds=2,
        heartbeat_interval=0.2,
    )
    dispatcher = AsyncRunDispatcher(
        queue=SQLiteRunQueue(database),
        agent=agent,
        worker=worker,
        owner_id="async-dispatcher",
        queue_lease_seconds=2,
        retry_delay_seconds=0,
    )
    return dispatcher, agent, worker, selected_provider


def test_async_dispatcher_submits_and_executes_durable_run(tmp_path: Path) -> None:
    async def scenario() -> None:
        dispatcher, agent, _, provider = build_dispatcher(tmp_path / "dispatch.db")
        submitted = await dispatcher.submit("Please answer", run_id="async-dispatch")
        assert submitted.status == QueueTaskStatus.PENDING

        outcome = await dispatcher.run_once()

        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.COMPLETED
        assert outcome.agent_result is not None
        assert outcome.agent_result.output == "async queued answer"
        assert outcome.agent_result.run_id == "async-dispatch"
        assert provider.calls == 1
        state = agent.checkpoint_store.load("async-dispatch")
        assert state is not None and state.status == RunStatus.COMPLETED
        assert (await asyncio.to_thread(dispatcher.queue.load, "async-dispatch")).status == QueueTaskStatus.COMPLETED

    asyncio.run(scenario())


def test_async_dispatcher_retries_when_run_lease_is_busy(tmp_path: Path) -> None:
    async def scenario() -> None:
        dispatcher, _, worker, provider = build_dispatcher(tmp_path / "busy.db")
        await dispatcher.submit("Retry me", run_id="async-busy")
        held = await asyncio.to_thread(
            worker.lease_store.acquire, "async-busy", "other-worker", 10
        )
        assert held is not None

        first = await dispatcher.run_once()
        assert first is not None
        assert first.task.status == QueueTaskStatus.PENDING
        assert "WorkerLeaseUnavailable" in (first.error or "")
        assert provider.calls == 0

        await asyncio.to_thread(worker.lease_store.release, held)
        second = await dispatcher.run_once()
        assert second is not None
        assert second.task.status == QueueTaskStatus.COMPLETED
        assert provider.calls == 1

    asyncio.run(scenario())


def test_async_dispatcher_dead_letters_unknown_tool_outcome(tmp_path: Path) -> None:
    from agent_engineering.execution import ToolExecutionRecord, ToolExecutionStatus

    async def scenario() -> None:
        database = tmp_path / "unknown.db"
        provider = AsyncFinalProvider()
        dispatcher, agent, _, _ = build_dispatcher(database, provider)
        await dispatcher.submit("Resume pending tool", run_id="async-unknown")
        agent.initialize_run("Resume pending tool", run_id="async-unknown")
        ledger = agent.execution_ledger
        ledger.start(
            ToolExecutionRecord(
                run_id="async-unknown",
                tool_call_id="call-unknown",
                idempotency_key="async-unknown:call-unknown",
                tool_name="side_effect",
                status=ToolExecutionStatus.RUNNING,
            )
        )
        from agent_engineering.models import ToolCall
        state = agent.checkpoint_store.load("async-unknown")
        agent.checkpoint_store.save(
            replace(
                state,
                messages=state.messages
                + (
                    Message(
                        role="assistant",
                        content=None,
                        tool_calls=(
                            ToolCall(
                                id="call-unknown", name="side_effect", arguments={}
                            ),
                        ),
                    ),
                ),
            )
        )

        outcome = await dispatcher.run_once()
        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.DEAD
        assert "ToolOutcomeUnknown" in (outcome.error or "")
        assert provider.calls == 0

    asyncio.run(scenario())


def test_async_dispatcher_shutdown_stops_future_claims(tmp_path: Path) -> None:
    async def scenario() -> None:
        dispatcher, _, _, provider = build_dispatcher(tmp_path / "shutdown.db")
        await dispatcher.submit("Do not start", run_id="async-shutdown")
        await dispatcher.shutdown()

        assert await dispatcher.run_once() is None
        assert (await asyncio.to_thread(dispatcher.queue.load, "async-shutdown")).status == QueueTaskStatus.PENDING
        assert provider.calls == 0

    asyncio.run(scenario())


def test_async_dispatcher_shutdown_drains_active_run(tmp_path: Path) -> None:
    async def scenario() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()

        class BlockingProvider:
            async def complete(self, messages, tools=()):
                entered.set()
                await release.wait()
                return Message(role="assistant", content="drained")

        dispatcher, _, _, _ = build_dispatcher(
            tmp_path / "drain.db", BlockingProvider()
        )
        await dispatcher.submit("Drain me", run_id="async-drain")
        dispatch_task = asyncio.create_task(dispatcher.run_once())
        await entered.wait()
        shutdown_task = asyncio.create_task(dispatcher.shutdown())
        await asyncio.sleep(0)
        assert not shutdown_task.done()
        release.set()
        outcome = await dispatch_task
        await shutdown_task
        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.COMPLETED

    asyncio.run(scenario())
