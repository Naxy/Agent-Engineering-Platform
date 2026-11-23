import logging
from collections.abc import Sequence
from typing import Any

from agent_engineering.agent import Agent
from agent_engineering.models import Message, ToolCall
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
    assert "Tool call requested: name=lookup arguments={'key': 'status'}" in caplog.text
    assert "Tool execution completed: name=lookup result=ready" in caplog.text


def test_agent_rejects_empty_input() -> None:
    agent = Agent(provider=FakeProvider(), tools=ToolRegistry())
    try:
        agent.run("  ")
    except ValueError as exc:
        assert "must not be empty" in str(exc)
    else:
        raise AssertionError("expected ValueError")
