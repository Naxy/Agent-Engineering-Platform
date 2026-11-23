import logging
from collections.abc import Sequence
from typing import Any

import pytest

from agent_engineering.agent import Agent
from agent_engineering.models import Message, ToolCall
from agent_engineering.runtime import AgentEventType
from agent_engineering.tools import FunctionTool, ToolRegistry


class FakeProvider:
    def __init__(self) -> None:
        self.calls = 0

    def complete(
        self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
    ) -> Message:
        self.calls += 1
        if self.calls == 1:
            assert tools
            return Message(
                role="assistant",
                tool_calls=(ToolCall(id="call-1", name="lookup", arguments={"key": "status"}),),
            )
        assert messages[-1].role == "tool"
        assert messages[-1].content == '"ready"'
        return Message(role="assistant", content="The status is ready.")


def make_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        FunctionTool(
            name="lookup",
            description="Look up a value",
            parameters={
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
                "additionalProperties": False,
            },
            handler=lambda key: "ready" if key == "status" else "unknown",
        )
    )
    return registry


def test_agent_executes_tool_then_returns_final_answer(caplog: Any) -> None:
    caplog.set_level(logging.INFO)
    provider = FakeProvider()
    agent = Agent(provider=provider, tools=make_registry())

    assert agent.run("Check the status") == "The status is ready."
    assert provider.calls == 2
    assert "Tool execution completed:" in caplog.text


def test_run_result_contains_trace_identity_and_counters() -> None:
    agent = Agent(provider=FakeProvider(), tools=make_registry())

    result = agent.run_with_result("Check the status")

    assert result.output == "The status is ready."
    assert result.turns == 2
    assert result.tool_calls == 1
    assert result.run_id


def test_agent_emits_correlated_lifecycle_events() -> None:
    events = []
    agent = Agent(provider=FakeProvider(), tools=make_registry(), event_handler=events.append)

    result = agent.run_with_result("Check the status")

    assert [event.event_type for event in events] == [
        AgentEventType.RUN_STARTED,
        AgentEventType.MODEL_REQUEST_STARTED,
        AgentEventType.MODEL_RESPONSE_RECEIVED,
        AgentEventType.TOOL_CALL_REQUESTED,
        AgentEventType.TOOL_EXECUTION_STARTED,
        AgentEventType.TOOL_EXECUTION_COMPLETED,
        AgentEventType.MODEL_REQUEST_STARTED,
        AgentEventType.MODEL_RESPONSE_RECEIVED,
        AgentEventType.RUN_COMPLETED,
    ]
    assert {event.run_id for event in events} == {result.run_id}
    assert all(event.occurred_at for event in events)
    assert events[3].tool_name == "lookup"
    assert events[5].duration_ms is not None


def test_event_handler_failure_does_not_break_agent() -> None:
    def broken_handler(event: object) -> None:
        raise RuntimeError("telemetry unavailable")

    agent = Agent(
        provider=FakeProvider(),
        tools=make_registry(),
        event_handler=broken_handler,
    )

    assert agent.run("Check the status") == "The status is ready."


def test_agent_emits_failed_event_when_turn_limit_is_exceeded() -> None:
    class EndlessProvider:
        def complete(
            self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
        ) -> Message:
            return Message(
                role="assistant",
                tool_calls=(ToolCall(id="call-loop", name="lookup", arguments={"key": "x"}),),
            )

    events = []
    agent = Agent(
        provider=EndlessProvider(),
        tools=make_registry(),
        max_turns=1,
        event_handler=events.append,
    )

    with pytest.raises(RuntimeError, match="exceeded maximum turns"):
        agent.run("Loop")

    assert events[-1].event_type == AgentEventType.RUN_FAILED
    assert events[-1].error_type == "RuntimeError"


def test_agent_rejects_empty_input() -> None:
    agent = Agent(provider=FakeProvider(), tools=ToolRegistry())
    with pytest.raises(ValueError, match="must not be empty"):
        agent.run("  ")
