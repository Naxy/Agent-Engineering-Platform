from collections.abc import Sequence

import pytest

from agent_engineering.context import (
    ContextBudgetExceeded,
    ContextManager,
    InvalidContextHistory,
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
    assert result.total_messages == 4
    assert result.retained_messages == 2
    assert result.retained_groups == 1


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


def test_context_keeps_tool_output_with_matching_call() -> None:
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


def test_context_rejects_orphaned_tool_output() -> None:
    manager = ContextManager(max_tokens=1000, token_counter=CharacterCounter())
    messages = (
        Message(role="system", content="policy"),
        Message(role="tool", tool_call_id="missing-call", content="orphan"),
    )

    with pytest.raises(InvalidContextHistory, match="orphaned tool result"):
        manager.build(messages)


def test_context_rejects_incomplete_tool_call_group() -> None:
    manager = ContextManager(max_tokens=1000, token_counter=CharacterCounter())
    messages = (
        Message(
            role="assistant",
            tool_calls=(
                ToolCall(id="call-a", name="lookup", arguments={}),
                ToolCall(id="call-b", name="search", arguments={}),
            ),
        ),
        Message(role="tool", tool_call_id="call-a", content="only one result"),
    )

    with pytest.raises(InvalidContextHistory, match="missing one or more"):
        manager.build(messages)


def test_context_rejects_unexpected_tool_result_id() -> None:
    manager = ContextManager(max_tokens=1000, token_counter=CharacterCounter())
    messages = (
        Message(
            role="assistant",
            tool_calls=(ToolCall(id="call-a", name="lookup", arguments={}),),
        ),
        Message(role="tool", tool_call_id="different-call", content="wrong result"),
    )

    with pytest.raises(InvalidContextHistory, match="unexpected or duplicate"):
        manager.build(messages)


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


def test_agent_sends_bounded_context_but_keeps_full_checkpoint() -> None:
    from agent_engineering.agent import Agent
    from agent_engineering.checkpoint import (
        AgentRunState,
        InMemoryCheckpointStore,
        RunStatus,
    )
    from agent_engineering.tools import ToolRegistry

    class CapturingProvider:
        def __init__(self) -> None:
            self.seen: tuple[Message, ...] = ()

        def complete(self, messages, tools=()):
            self.seen = tuple(messages)
            return Message(role="assistant", content="done")

    system = Message(role="system", content="policy")
    old_user = Message(role="user", content="old question")
    old_answer = Message(role="assistant", content="old answer")
    latest_user = Message(role="user", content="new question")
    store = InMemoryCheckpointStore()
    store.save(
        AgentRunState(
            run_id="context-resume",
            status=RunStatus.RUNNING,
            messages=(system, old_user, old_answer, latest_user),
            current_turn=1,
        )
    )
    provider = CapturingProvider()
    events = []
    agent = Agent(
        provider=provider,
        tools=ToolRegistry(),
        checkpoint_store=store,
        context_manager=ContextManager(max_tokens=28, token_counter=CharacterCounter()),
        event_handler=events.append,
    )

    result = agent.resume("context-resume")

    assert result.output == "done"
    assert provider.seen == (system, latest_user)
    context_events = [
        event for event in events if event.event_type.value == "context.built"
    ]
    assert len(context_events) == 1
    assert context_events[0].estimated_tokens == 20
    assert context_events[0].budget_tokens == 28
    assert context_events[0].retained_messages == 2
    assert context_events[0].dropped_messages == 2
    saved = store.load("context-resume")
    assert saved is not None
    assert saved.messages == (
        system,
        old_user,
        old_answer,
        latest_user,
        Message(role="assistant", content="done"),
    )
