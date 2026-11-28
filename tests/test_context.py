from collections.abc import Sequence

import pytest

from agent_engineering.context import (
    ContextBudgetExceeded,
    ContextManager,
    ContextSummary,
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


def test_context_compacts_older_groups_and_carries_summary_forward() -> None:
    class RecordingSummarizer:
        def __init__(self) -> None:
            self.calls = []

        def summarize(self, messages, *, previous_summary=None) -> str:
            self.calls.append((tuple(messages), previous_summary))
            return "key facts"

    summarizer = RecordingSummarizer()
    manager = ContextManager(
        max_tokens=125,
        summary_max_tokens=110,
        token_counter=CharacterCounter(),
        summarizer=summarizer,
    )
    messages = [Message(role="system", content="policy")]
    for index in range(20):
        messages.extend(
            (
                Message(role="user", content=f"q{index}"),
                Message(role="assistant", content=f"a{index}"),
            )
        )

    first = manager.build(messages)

    assert first.summary is not None
    assert first.summary.covered_messages > 0
    assert first.compacted_messages == first.summary.covered_messages
    assert first.estimated_tokens <= first.budget_tokens
    assert first.retained_messages == len(first.messages)
    assert len(summarizer.calls) == 1
    assert first.messages[1].role == "user"
    assert "Earlier conversation summary" in (first.messages[1].content or "")

    messages.extend(
        (
            Message(role="user", content="q20"),
            Message(role="assistant", content="a20"),
            Message(role="user", content="q21"),
            Message(role="assistant", content="a21"),
        )
    )
    second = manager.build(messages, summary=first.summary)

    assert second.summary is not None
    assert second.summary.covered_messages > first.summary.covered_messages
    assert summarizer.calls[1][1] == "key facts"
    assert second.estimated_tokens <= second.budget_tokens


def test_context_summary_requires_complete_group_boundary() -> None:

    manager = ContextManager(max_tokens=1000, token_counter=CharacterCounter())
    messages = (
        Message(role="user", content="question"),
        Message(role="assistant", content="answer"),
    )

    with pytest.raises(ValueError, match="complete conversation-group boundary"):
        manager.build(
            messages,
            summary=ContextSummary(text="summary", covered_messages=3),
        )


def test_agent_persists_compaction_summary_and_keeps_full_transcript() -> None:
    from agent_engineering.agent import Agent
    from agent_engineering.checkpoint import AgentRunState, InMemoryCheckpointStore, RunStatus
    from agent_engineering.execution import ToolOutcomeUnknown
    from agent_engineering.tools import ToolRegistry

    class RecordingSummarizer:
        def summarize(self, messages, *, previous_summary=None) -> str:
            return "durable key facts"

    class UnexpectedSummarizer:
        def summarize(self, messages, *, previous_summary=None) -> str:
            raise AssertionError("already summarized history must not be summarized again")

    class InterruptingProvider:
        def complete(self, messages, tools=()):
            raise ToolOutcomeUnknown("simulated interruption after summary checkpoint")

    class CapturingProvider:
        def __init__(self) -> None:
            self.seen = ()

        def complete(self, messages, tools=()):
            self.seen = tuple(messages)
            return Message(role="assistant", content="done")

    messages = [Message(role="system", content="policy")]
    for index in range(20):
        messages.extend(
            (
                Message(role="user", content=f"q{index}"),
                Message(role="assistant", content=f"a{index}"),
            )
        )
    messages.append(Message(role="user", content="q20"))
    store = InMemoryCheckpointStore()
    store.save(
        AgentRunState(
            run_id="compaction-resume",
            status=RunStatus.RUNNING,
            messages=tuple(messages),
            current_turn=1,
        )
    )
    first_events = []
    first_agent = Agent(
        provider=InterruptingProvider(),
        tools=ToolRegistry(),
        checkpoint_store=store,
        event_handler=first_events.append,
        context_manager=ContextManager(
            max_tokens=125,
            summary_max_tokens=110,
            token_counter=CharacterCounter(),
            summarizer=RecordingSummarizer(),
        ),
    )

    with pytest.raises(ToolOutcomeUnknown, match="simulated interruption"):
        first_agent.resume("compaction-resume")

    interrupted = store.load("compaction-resume")
    assert interrupted is not None
    assert interrupted.status == RunStatus.RUNNING
    assert interrupted.context_summary is not None
    assert interrupted.context_summary.text == "durable key facts"
    assert interrupted.messages == tuple(messages)
    first_context_events = [
        event for event in first_events if event.event_type.value == "context.built"
    ]
    assert len(first_context_events) == 1
    assert (
        first_context_events[0].compacted_messages
        == interrupted.context_summary.covered_messages
    )

    provider = CapturingProvider()
    resumed_events = []
    resumed_agent = Agent(
        provider=provider,
        tools=ToolRegistry(),
        checkpoint_store=store,
        event_handler=resumed_events.append,
        context_manager=ContextManager(
            max_tokens=125,
            summary_max_tokens=110,
            token_counter=CharacterCounter(),
            summarizer=UnexpectedSummarizer(),
        ),
    )

    result = resumed_agent.resume("compaction-resume")

    assert result.output == "done"
    assert any(
        "Earlier conversation summary" in (message.content or "")
        for message in provider.seen
    )
    saved = store.load("compaction-resume")
    assert saved is not None
    assert saved.context_summary == interrupted.context_summary
    assert len(saved.messages) == len(messages) + 1
    assert saved.messages[: len(messages)] == tuple(messages)
    resumed_context_events = [
        event for event in resumed_events if event.event_type.value == "context.built"
    ]
    assert len(resumed_context_events) == 1
    assert resumed_context_events[0].compacted_messages == 0
