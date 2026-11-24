from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from agent_engineering.agent import Agent
from agent_engineering.checkpoint import AgentRunState, InMemoryCheckpointStore, RunStatus
from agent_engineering.execution import (
    SQLiteExecutionLedger,
    ToolExecutionContext,
    ToolExecutionRecord,
    ToolExecutionStatus,
    ToolOutcomeUnknown,
)
from agent_engineering.models import Message, ToolCall
from agent_engineering.tools import FunctionTool, ToolRegistry


def _running_checkpoint(store: InMemoryCheckpointStore, run_id: str, call_id: str) -> None:
    store.save(
        AgentRunState(
            run_id=run_id,
            status=RunStatus.RUNNING,
            messages=(
                Message(role="system", content="Be helpful"),
                Message(role="user", content="Run the tool"),
                Message(
                    role="assistant",
                    tool_calls=(
                        ToolCall(
                            id=call_id,
                            name="side_effect",
                            arguments={"value": "x"},
                        ),
                    ),
                ),
            ),
            current_turn=1,
        )
    )


def test_idempotency_key_is_stable_per_run_and_tool_call() -> None:
    first = ToolExecutionContext.create("run-a", "call-1")
    repeated = ToolExecutionContext.create("run-a", "call-1")
    another_call = ToolExecutionContext.create("run-a", "call-2")
    another_run = ToolExecutionContext.create("run-b", "call-1")

    assert first.idempotency_key == repeated.idempotency_key
    assert first.idempotency_key != another_call.idempotency_key
    assert first.idempotency_key != another_run.idempotency_key


def test_sqlite_ledger_replays_succeeded_result_after_recreation(tmp_path: Any) -> None:
    database = tmp_path / "executions.db"
    context = ToolExecutionContext.create("run-1", "call-1")
    record = ToolExecutionRecord(
        run_id=context.run_id,
        tool_call_id=context.tool_call_id,
        idempotency_key=context.idempotency_key,
        tool_name="side_effect",
        status=ToolExecutionStatus.RUNNING,
    )
    first = SQLiteExecutionLedger(database)
    started, created = first.start(record)
    assert created
    assert started.status == ToolExecutionStatus.RUNNING
    first.succeed(context.idempotency_key, '"done"')

    second = SQLiteExecutionLedger(database)
    replay, created_again = second.start(record)
    assert not created_again
    assert replay.status == ToolExecutionStatus.SUCCEEDED
    assert replay.result_content == '"done"'


def test_running_ledger_record_blocks_unsafe_reexecution(tmp_path: Any) -> None:
    database = tmp_path / "executions.db"
    context = ToolExecutionContext.create("run-unknown", "call-unknown")
    ledger = SQLiteExecutionLedger(database)
    ledger.start(
        ToolExecutionRecord(
            run_id=context.run_id,
            tool_call_id=context.tool_call_id,
            idempotency_key=context.idempotency_key,
            tool_name="side_effect",
            status=ToolExecutionStatus.RUNNING,
        )
    )

    executions: list[str] = []
    registry = ToolRegistry()
    registry.register(
        FunctionTool(
            name="side_effect",
            description="A side effect",
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            handler=lambda value: executions.append(value) or "done",
        )
    )
    checkpoints = InMemoryCheckpointStore()
    _running_checkpoint(checkpoints, "run-unknown", "call-unknown")
    agent = Agent(
        provider=object(),  # The pending tool must be reconciled before the model is called.
        tools=registry,
        checkpoint_store=checkpoints,
        execution_ledger=ledger,
    )

    with pytest.raises(ToolOutcomeUnknown, match="reconcile"):
        agent.resume("run-unknown")

    assert executions == []
    saved = checkpoints.load("run-unknown")
    assert saved is not None
    assert saved.status == RunStatus.RUNNING


def test_agent_reuses_ledger_result_without_repeating_side_effect(tmp_path: Any) -> None:
    database = tmp_path / "executions.db"
    ledger = SQLiteExecutionLedger(database)
    context = ToolExecutionContext.create("run-replay", "call-replay")
    ledger.start(
        ToolExecutionRecord(
            run_id=context.run_id,
            tool_call_id=context.tool_call_id,
            idempotency_key=context.idempotency_key,
            tool_name="side_effect",
            status=ToolExecutionStatus.RUNNING,
        )
    )
    ledger.succeed(context.idempotency_key, '"already-done"')

    executions: list[str] = []
    registry = ToolRegistry()
    registry.register(
        FunctionTool(
            name="side_effect",
            description="A side effect",
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            handler=lambda value: executions.append(value) or "new-result",
        )
    )

    class FinalProvider:
        def complete(
            self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
        ) -> Message:
            assert messages[-1].content == '"already-done"'
            return Message(role="assistant", content="Recovered.")

    checkpoints = InMemoryCheckpointStore()
    _running_checkpoint(checkpoints, "run-replay", "call-replay")
    agent = Agent(
        provider=FinalProvider(),
        tools=registry,
        checkpoint_store=checkpoints,
        execution_ledger=SQLiteExecutionLedger(database),
    )

    result = agent.resume("run-replay")

    assert result.output == "Recovered."
    assert executions == []


def test_context_handler_receives_stable_idempotency_key() -> None:
    received: list[ToolExecutionContext] = []
    registry = ToolRegistry()
    registry.register(
        FunctionTool(
            name="contextual",
            description="Needs execution context",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
            handler=lambda: pytest.fail("legacy handler must not be used"),
            context_handler=lambda context, arguments: received.append(context) or "ok",
        )
    )
    context = ToolExecutionContext.create("run-context", "call-context")

    assert registry.execute("contextual", {}, context=context) == "ok"
    assert received == [context]
