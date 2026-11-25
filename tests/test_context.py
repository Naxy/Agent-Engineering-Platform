from collections.abc import Sequence

import pytest

from agent_engineering.context import (
    ContextBudgetExceeded,
    ContextManager,
    TokenCounter,
)
from agent_engineering.models import Message, ToolCall


class CharacterCounter:
    def count(self, messages: Sequence[Message]) -> int:
        return sum(len(message.content or "") + 1 for message in messages)


def test_context_keeps_system_and_newest_messages_within_budget() -> None:
    manager = ContextManager(max_tokens=28, token_counter=CharacterCounter())
    messages = (
        Message(role="system", content="policy"),
        Message(role="user", content="old question"),
        Message(role="assistant", content="old answer"),
        Message(role="user", content="new question"),
    )

    result = manager.build(messages)

    assert result.messages == (messages[0], messages[3])
    assert result.estimated_tokens <= result.budget_tokens
    assert result.dropped_messages == 2


def test_context_keeps_tool_call_and_outputs_as_one_group() -> None:
    manager = ContextManager(max_tokens=1000, token_counter=CharacterCounter())
    assistant = Message(
        role="assistant",
        tool_calls=(
            ToolCall(id="call-a", name="lookup", arguments={}),
            ToolCall(id="call-b", name="search", arguments={}),
        ),
    )
    tool_a = Message(role="tool", tool_call_id="call-a", content="A")
    tool_b = Message(role="tool", tool_call_id="call-b", content="B")
    messages = (
        Message(role="system", content="policy"),
        Message(role="user", content="question"),
        assistant,
        tool_a,
        tool_b,
        Message(role="assistant", content="answer"),
    )

    result = manager.build(messages)

    assert result.messages == messages


def test_context_does_not_send_orphaned_tool_output() -> None:
    manager = ContextManager(max_tokens=1000, token_counter=CharacterCounter())
    messages = (
        Message(role="system", content="policy"),
        Message(
            role="assistant",
            tool_calls=(ToolCall(id="call-a", name="lookup", arguments={}),),
        ),
        Message(role="tool", tool_call_id="call-a", content="result"),
    )

    assert manager.build(messages).messages == messages


def test_context_reserves_output_budget() -> None:
    manager = ContextManager(
        max_tokens=20,
        reserve_tokens=5,
        token_counter=CharacterCounter(),
    )
    result = manager.build((Message(role="system", content="x"),))
    assert result.budget_tokens == 15
    assert result.estimated_tokens <= 15


def test_context_rejects_system_prompt_over_budget() -> None:
    manager = ContextManager(max_tokens=3, token_counter=CharacterCounter())
    with pytest.raises(ContextBudgetExceeded, match="system context"):
        manager.build((Message(role="system", content="too long"),))


def test_context_rejects_newest_group_over_budget() -> None:
    manager = ContextManager(max_tokens=5, token_counter=CharacterCounter())
    with pytest.raises(ContextBudgetExceeded, match="newest conversation group"):
        manager.build((Message(role="user", content="too long"),))


def test_context_validates_token_counter_result() -> None:
    class InvalidCounter:
        def count(self, messages: Sequence[Message]) -> int:
            return -1

    manager = ContextManager(max_tokens=100, token_counter=InvalidCounter())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="non-negative integer"):
        manager.build((Message(role="user", content="hi"),))
