from __future__ import annotations

import asyncio

import pytest

from agent_engineering.async_agent import AsyncAgent
from agent_engineering.async_tools import AsyncFunctionTool, AsyncToolRegistry
from agent_engineering.checkpoint import AgentRunState, InMemoryCheckpointStore, RunStatus
from agent_engineering.execution import (
    InMemoryExecutionLedger,
    ToolExecutionContext,
    ToolExecutionRecord,
    ToolExecutionStatus,
    ToolOutcomeUnknown,
)
from agent_engineering.models import Message, ToolCall
from agent_engineering.runtime_control import (
    CancellationToken,
    RunCancelledError,
    RunControl,
    RunDeadline,
    RunDeadlineExceeded,
)


class SequenceProvider:
    def __init__(self, *responses: Message) -> None:
        self.responses = list(responses)
        self.calls = 0

    async def complete(self, messages, tools=()):
        self.calls += 1
        await asyncio.sleep(0)
        return self.responses.pop(0)


def add_tool(registry: AsyncToolRegistry, handler) -> None:
    registry.register(
        AsyncFunctionTool(
            name="add",
            description="Add two integers",
            parameters={
                "type": "object",
                "properties": {
                    "left": {"type": "integer"},
                    "right": {"type": "integer"},
                },
                "required": ["left", "right"],
                "additionalProperties": False,
            },
            handler=handler,
        )
    )


def tool_response(call_id: str = "call-1") -> Message:
    return Message(
        role="assistant",
        tool_calls=(
            ToolCall(
                id=call_id,
                name="add",
                arguments={"left": 2, "right": 3},
            ),
        ),
    )


def test_async_agent_awaits_provider_without_blocking_event_loop() -> None:
    class DelayedProvider:
        async def complete(self, messages, tools=()):
            await asyncio.sleep(0.02)
            return Message(role="assistant", content="done")

    async def run() -> tuple[str, int]:
        ticks = 0
        finished = asyncio.Event()

        async def ticker() -> None:
            nonlocal ticks
            while not finished.is_set():
                ticks += 1
                await asyncio.sleep(0)

        ticker_task = asyncio.create_task(ticker())
        agent = AsyncAgent(
            provider=DelayedProvider(),
            tools=AsyncToolRegistry(),
        )
        try:
            result = await agent.run("hello")
        finally:
            finished.set()
            await ticker_task
        return result, ticks

    result, ticks = asyncio.run(run())
    assert result == "done"
    assert ticks > 1


def test_async_agent_executes_tool_and_persists_checkpoint_and_ledger() -> None:
    async def add(left: int, right: int) -> int:
        await asyncio.sleep(0)
        return left + right

    tools = AsyncToolRegistry()
    add_tool(tools, add)
    provider = SequenceProvider(tool_response(), Message(role="assistant", content="5"))
    checkpoints = InMemoryCheckpointStore()
    ledger = InMemoryExecutionLedger()
    agent = AsyncAgent(
        provider=provider,
        tools=tools,
        checkpoint_store=checkpoints,
        execution_ledger=ledger,
    )

    result = asyncio.run(agent.run_with_result("calculate"))

    state = checkpoints.load(result.run_id)
    record = ledger.load(
        ToolExecutionContext.create(result.run_id, "call-1").idempotency_key
    )
    assert result.output == "5"
    assert result.tool_calls == 1
    assert state is not None and state.status == RunStatus.COMPLETED
    assert state.messages[-2].role == "tool"
    assert state.messages[-2].content == "5"
    assert record is not None and record.status == ToolExecutionStatus.SUCCEEDED


def test_cooperative_cancel_after_tool_persists_success_before_observation() -> None:
    token = CancellationToken()

    async def add(left: int, right: int) -> int:
        token.cancel("stop after side effect")
        return left + right

    tools = AsyncToolRegistry()
    add_tool(tools, add)
    provider = SequenceProvider(tool_response(), Message(role="assistant", content="unused"))
    checkpoints = InMemoryCheckpointStore()
    ledger = InMemoryExecutionLedger()
    events = []
    agent = AsyncAgent(
        provider=provider,
        tools=tools,
        checkpoint_store=checkpoints,
        execution_ledger=ledger,
        event_handler=events.append,
    )

    async def run():
        with pytest.raises(RunCancelledError):
            await agent.run("calculate", run_control=RunControl(cancellation=token))

    asyncio.run(run())
    run_id = events[0].run_id
    state = checkpoints.load(run_id)
    record = ledger.load(ToolExecutionContext.create(run_id, "call-1").idempotency_key)
    assert state is not None and state.status == RunStatus.RUNNING
    assert state.messages[-1].role == "tool"
    assert state.messages[-1].content == "5"
    assert record is not None and record.status == ToolExecutionStatus.SUCCEEDED
    assert provider.calls == 1


def test_asyncio_task_cancel_during_tool_leaves_unknown_ledger_outcome() -> None:
    entered = asyncio.Event()
    calls = 0

    async def slow_tool(left: int, right: int) -> int:
        nonlocal calls
        calls += 1
        entered.set()
        await asyncio.Event().wait()
        return left + right

    tools = AsyncToolRegistry()
    add_tool(tools, slow_tool)
    provider = SequenceProvider(tool_response())
    checkpoints = InMemoryCheckpointStore()
    ledger = InMemoryExecutionLedger()
    events = []
    agent = AsyncAgent(
        provider=provider,
        tools=tools,
        checkpoint_store=checkpoints,
        execution_ledger=ledger,
        event_handler=events.append,
    )

    async def run() -> None:
        task = asyncio.create_task(agent.run_with_result("calculate"))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        run_id = events[0].run_id
        state = checkpoints.load(run_id)
        assert state is not None and state.status == RunStatus.RUNNING
        assert state.messages[-1].role == "assistant"
        # The ledger entry is still RUNNING; retry must not call the tool again.
        context = ToolExecutionContext.create(run_id, "call-1")
        record = ledger.load(context.idempotency_key)
        assert record is not None and record.status == ToolExecutionStatus.RUNNING
        with pytest.raises(ToolOutcomeUnknown):
            await agent.resume(run_id)
        assert calls == 1

    asyncio.run(run())


def test_resume_replays_ledger_success_when_checkpoint_missed_tool_message() -> None:
    tools = AsyncToolRegistry()

    async def should_not_run(left: int, right: int) -> int:
        raise AssertionError("durably successful tool must not execute again")

    add_tool(tools, should_not_run)
    provider = SequenceProvider(Message(role="assistant", content="recovered"))
    checkpoints = InMemoryCheckpointStore()
    ledger = InMemoryExecutionLedger()
    run_id = "resume-run"
    context = ToolExecutionContext.create(run_id, "call-1")
    ledger.start(
        ToolExecutionRecord(
            run_id=run_id,
            tool_call_id="call-1",
            idempotency_key=context.idempotency_key,
            tool_name="add",
            status=ToolExecutionStatus.RUNNING,
        )
    )
    ledger.succeed(context.idempotency_key, "5")
    checkpoints.save(
        AgentRunState(
            run_id=run_id,
            status=RunStatus.RUNNING,
            messages=(
                Message(role="system", content="system"),
                Message(role="user", content="calculate"),
                tool_response(),
            ),
            current_turn=1,
        )
    )
    agent = AsyncAgent(
        provider=provider,
        tools=tools,
        checkpoint_store=checkpoints,
        execution_ledger=ledger,
    )

    result = asyncio.run(agent.resume(run_id))
    state = checkpoints.load(run_id)
    assert result.output == "recovered"
    assert state is not None and state.status == RunStatus.COMPLETED
    assert any(message.role == "tool" and message.content == "5" for message in state.messages)


def test_asyncio_cancel_during_provider_keeps_running_checkpoint() -> None:
    entered = asyncio.Event()

    class BlockingProvider:
        async def complete(self, messages, tools=()):
            entered.set()
            await asyncio.Event().wait()
            return Message(role="assistant", content="unreachable")

    checkpoints = InMemoryCheckpointStore()
    events = []
    agent = AsyncAgent(
        provider=BlockingProvider(),
        tools=AsyncToolRegistry(),
        checkpoint_store=checkpoints,
        event_handler=events.append,
    )

    async def run() -> None:
        task = asyncio.create_task(agent.run_with_result("hello"))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # One RUNNING checkpoint is retained; provider response was not committed.
        state = checkpoints.load(events[0].run_id)
        assert state is not None and state.status == RunStatus.RUNNING
        assert [message.role for message in state.messages] == ["system", "user"]

    asyncio.run(run())



def test_deadline_expiry_preserves_running_checkpoint() -> None:
    provider = SequenceProvider(Message(role="assistant", content="unreachable"))
    checkpoints = InMemoryCheckpointStore()
    events = []
    agent = AsyncAgent(
        provider=provider,
        tools=AsyncToolRegistry(),
        checkpoint_store=checkpoints,
        event_handler=events.append,
    )

    async def run() -> None:
        with pytest.raises(RunDeadlineExceeded):
            await agent.run(
                "hello",
                run_control=RunControl(deadline=RunDeadline.after(0)),
            )

    asyncio.run(run())
    state = checkpoints.load(events[0].run_id)
    assert state is not None and state.status == RunStatus.RUNNING
    assert provider.calls == 0
