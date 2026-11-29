import logging
from collections.abc import Sequence
from typing import Any

import pytest

from agent_engineering.agent import Agent
from agent_engineering.checkpoint import InMemoryCheckpointStore, RunStatus
from agent_engineering.models import Message, ToolCall
from agent_engineering.runtime import AgentEventType
from agent_engineering.runtime_control import CancellationToken, RunCancelledError, RunControl
from agent_engineering.tools import FunctionTool, ToolError, ToolRegistry
from agent_engineering.tracing import InMemoryTraceStore, SpanKind, SpanStatus


class FakeProvider:
    def __init__(self) -> None:
        self.calls = 0
        self.schemas_seen: list[list[dict[str, Any]]] = []

    def complete(
        self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
    ) -> Message:
        self.calls += 1
        self.schemas_seen.append(list(tools))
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
    registry.register(
        FunctionTool(
            name="delete_record",
            description="Delete a record",
            parameters={
                "type": "object",
                "properties": {"record_id": {"type": "string"}},
                "required": ["record_id"],
                "additionalProperties": False,
            },
            handler=lambda record_id: f"deleted:{record_id}",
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


def test_agent_tool_allowlist_filters_schemas_and_enforces_execution() -> None:
    class UnauthorizedProvider:
        def __init__(self) -> None:
            self.schemas_seen: list[dict[str, Any]] = []

        def complete(
            self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
        ) -> Message:
            self.schemas_seen = list(tools)
            if messages[-1].role != "tool":
                return Message(
                    role="assistant",
                    tool_calls=(
                        ToolCall(
                            id="call-delete",
                            name="delete_record",
                            arguments={"record_id": "sensitive"},
                        ),
                    ),
                )
            assert "tool not allowed by run policy" in (messages[-1].content or "")
            return Message(role="assistant", content="The operation was denied.")

    provider = UnauthorizedProvider()
    events = []
    agent = Agent(
        provider=provider,
        tools=make_registry(),
        allowed_tools={"lookup"},
        event_handler=events.append,
    )

    assert agent.run("Delete the record") == "The operation was denied."
    assert [schema["function"]["name"] for schema in provider.schemas_seen] == [
        "lookup"
    ]
    assert events[5].event_type == AgentEventType.TOOL_EXECUTION_FAILED
    assert events[5].error_type == "ToolError"


def test_agent_rejects_unknown_tool_in_allowlist() -> None:
    with pytest.raises(ToolError, match="unknown tools in allowlist"):
        Agent(provider=FakeProvider(), tools=make_registry(), allowed_tools={"missing"})


def test_agent_rejects_empty_input() -> None:
    agent = Agent(provider=FakeProvider(), tools=ToolRegistry())
    with pytest.raises(ValueError, match="must not be empty"):
        agent.run("  ")



def test_agent_persists_completed_run_checkpoints() -> None:
    store = InMemoryCheckpointStore()
    agent = Agent(
        provider=FakeProvider(),
        tools=make_registry(),
        checkpoint_store=store,
    )

    result = agent.run_with_result("Check the status")
    state = store.load(result.run_id)

    assert state is not None
    assert state.status == RunStatus.COMPLETED
    assert state.output == "The status is ready."
    assert state.current_turn == 2
    assert state.tool_call_count == 1
    assert state.version >= 4
    assert state.messages[-1].role == "assistant"


def test_agent_persists_failed_run_checkpoint() -> None:
    class BrokenProvider:
        def complete(
            self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
        ) -> Message:
            raise RuntimeError("provider unavailable")

    store = InMemoryCheckpointStore()
    events = []
    agent = Agent(
        provider=BrokenProvider(),
        tools=ToolRegistry(),
        checkpoint_store=store,
        event_handler=events.append,
    )

    with pytest.raises(RuntimeError, match="provider unavailable"):
        agent.run("Trigger provider error")

    state = store.load(events[0].run_id)
    assert state is not None
    assert state.status == RunStatus.FAILED



def test_agent_resume_restores_running_checkpoint_and_continues() -> None:
    from agent_engineering.checkpoint import AgentRunState

    class ResumableProvider:
        def __init__(self) -> None:
            self.restored_state: dict[str, Any] | None = None

        def import_state(self, state: dict[str, Any]) -> None:
            self.restored_state = state

        def complete(
            self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
        ) -> Message:
            assert messages[-1].role == "tool"
            assert messages[-1].tool_call_id == "call-1"
            return Message(role="assistant", content="Recovered successfully.")

    store = InMemoryCheckpointStore()
    store.save(
        AgentRunState(
            run_id="recover-1",
            status=RunStatus.RUNNING,
            messages=(
                Message(role="system", content="Be helpful"),
                Message(role="user", content="Look up status"),
                Message(
                    role="assistant",
                    tool_calls=(
                        ToolCall(id="call-1", name="lookup", arguments={"key": "status"}),
                    ),
                ),
            ),
            current_turn=1,
            tool_call_count=0,
            provider_state={"version": 1, "continuation": "opaque"},
        )
    )
    provider = ResumableProvider()
    agent = Agent(provider=provider, tools=make_registry(), checkpoint_store=store)

    result = agent.resume("recover-1")

    assert result.run_id == "recover-1"
    assert result.output == "Recovered successfully."
    assert result.turns == 2
    assert result.tool_calls == 1
    assert provider.restored_state == {"version": 1, "continuation": "opaque"}
    saved = store.load("recover-1")
    assert saved is not None
    assert saved.status == RunStatus.COMPLETED
    assert saved.messages[-2].role == "tool"


def test_agent_resume_skips_tool_results_already_in_checkpoint() -> None:
    from agent_engineering.checkpoint import AgentRunState

    executions: list[str] = []
    registry = ToolRegistry()
    for tool_name in ("first", "second"):
        registry.register(
            FunctionTool(
                name=tool_name,
                description=f"Execute {tool_name}",
                parameters={"type": "object", "properties": {}, "additionalProperties": False},
                handler=lambda name=tool_name: executions.append(name) or name,
            )
        )

    class ResumeProvider:
        def complete(
            self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
        ) -> Message:
            assert [message.tool_call_id for message in messages if message.role == "tool"] == [
                "call-first",
                "call-second",
            ]
            return Message(role="assistant", content="Both tools recovered.")

    store = InMemoryCheckpointStore()
    store.save(
        AgentRunState(
            run_id="recover-partial",
            status=RunStatus.RUNNING,
            messages=(
                Message(role="system", content="Be helpful"),
                Message(role="user", content="Run both"),
                Message(
                    role="assistant",
                    tool_calls=(
                        ToolCall(id="call-first", name="first", arguments={}),
                        ToolCall(id="call-second", name="second", arguments={}),
                    ),
                ),
                Message(
                    role="tool",
                    tool_call_id="call-first",
                    name="first",
                    content='"first"',
                ),
            ),
            current_turn=1,
            tool_call_count=1,
        )
    )
    agent = Agent(provider=ResumeProvider(), tools=registry, checkpoint_store=store)

    result = agent.resume("recover-partial")

    assert result.output == "Both tools recovered."
    assert executions == ["second"]


def test_agent_resume_rejects_missing_or_non_running_checkpoint() -> None:
    store = InMemoryCheckpointStore()
    agent = Agent(provider=FakeProvider(), tools=make_registry(), checkpoint_store=store)

    with pytest.raises(LookupError, match="checkpoint not found"):
        agent.resume("missing")

    from agent_engineering.checkpoint import AgentRunState

    store.save(
        AgentRunState(
            run_id="completed-run",
            status=RunStatus.COMPLETED,
            messages=(Message(role="assistant", content="done"),),
            output="done",
        )
    )
    with pytest.raises(ValueError, match="only RUNNING"):
        agent.resume("completed-run")



def test_agent_resume_from_sqlite_after_store_recreation(tmp_path: Any) -> None:
    from agent_engineering.checkpoint import AgentRunState, SQLiteCheckpointStore

    database = tmp_path / "resume.db"
    first_process_store = SQLiteCheckpointStore(database)
    first_process_store.save(
        AgentRunState(
            run_id="sqlite-restart",
            status=RunStatus.RUNNING,
            messages=(
                Message(role="system", content="Be helpful"),
                Message(role="user", content="Continue after restart"),
            ),
            current_turn=0,
            tool_call_count=0,
        )
    )

    class RestartedProvider:
        def complete(
            self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
        ) -> Message:
            assert messages[-1].content == "Continue after restart"
            return Message(role="assistant", content="Restored from SQLite.")

    # A distinct Store instance models reopening the database in a new process.
    second_process_store = SQLiteCheckpointStore(database)
    agent = Agent(
        provider=RestartedProvider(),
        tools=ToolRegistry(),
        checkpoint_store=second_process_store,
    )

    result = agent.resume("sqlite-restart")

    assert result.output == "Restored from SQLite."
    restored = second_process_store.load("sqlite-restart")
    assert restored is not None
    assert restored.status == RunStatus.COMPLETED



def test_initialize_run_is_idempotent_but_rejects_conflicting_input() -> None:
    checkpoints = InMemoryCheckpointStore()
    agent = Agent(
        provider=FakeProvider(),
        tools=make_registry(),
        checkpoint_store=checkpoints,
    )

    assert agent.initialize_run("original request", run_id="stable-run") == "stable-run"
    assert agent.initialize_run("original request", run_id="stable-run") == "stable-run"
    with pytest.raises(ValueError, match="different input"):
        agent.initialize_run("different request", run_id="stable-run")



def test_agent_records_hierarchical_trace_without_event_handler():
    trace_store = InMemoryTraceStore()
    agent = Agent(
        provider=FakeProvider(),
        tools=make_registry(),
        trace_store=trace_store,
    )

    result = agent.run_with_result("Check the status")

    spans = trace_store.get_trace(result.run_id)
    root = next(span for span in spans if span.kind == SpanKind.AGENT)
    models = [span for span in spans if span.kind == SpanKind.MODEL]
    tools = [span for span in spans if span.kind == SpanKind.TOOL]

    assert root.name == "agent.run"
    assert root.status == SpanStatus.OK
    assert root.ended_at is not None
    assert len(models) == 2
    assert all(span.parent_span_id == root.span_id for span in models + tools)
    assert all(span.status == SpanStatus.OK for span in models + tools)
    assert len(tools) == 1
    assert tools[0].name == "tool.lookup"
    assert dict(tools[0].attributes)["tool_name"] == "lookup"
    assert all(span.duration_ms is not None for span in spans)


def test_agent_records_failed_model_and_root_spans():
    class BrokenProvider:
        def complete(
            self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
        ) -> Message:
            raise RuntimeError("provider unavailable")

    trace_store = InMemoryTraceStore()
    events = []
    agent = Agent(
        provider=BrokenProvider(),
        tools=ToolRegistry(),
        trace_store=trace_store,
        event_handler=events.append,
    )

    with pytest.raises(RuntimeError, match="provider unavailable"):
        agent.run("Trigger provider error")

    spans = trace_store.get_trace(events[0].run_id)
    root = next(span for span in spans if span.kind == SpanKind.AGENT)
    model = next(span for span in spans if span.kind == SpanKind.MODEL)
    assert root.status == SpanStatus.ERROR
    assert model.status == SpanStatus.ERROR
    assert dict(model.attributes)["error_type"] == "RuntimeError"


def test_trace_store_failure_does_not_break_agent_execution():
    class BrokenTraceStore:
        def append(self, span: object) -> None:
            raise OSError("disk unavailable")

        def get_trace(self, trace_id: str) -> tuple:
            return ()

    agent = Agent(
        provider=FakeProvider(),
        tools=make_registry(),
        trace_store=BrokenTraceStore(),  # type: ignore[arg-type]
    )

    assert agent.run("Check the status") == "The status is ready."



def test_agent_cooperatively_cancels_before_provider_call() -> None:
    provider = FakeProvider()
    token = CancellationToken()
    token.cancel("stop now")
    agent = Agent(provider=provider, tools=make_registry())

    with pytest.raises(RunCancelledError, match="stop now"):
        agent.run_with_result("Check the status", run_control=RunControl(cancellation=token))

    assert provider.calls == 0


def test_agent_preserves_tool_result_checkpoint_when_cancelled_during_tool() -> None:
    store = InMemoryCheckpointStore()
    token = CancellationToken()
    registry = ToolRegistry()
    registry.register(
        FunctionTool(
            name="cancel_after_side_effect",
            description="Perform a side effect then request cancellation",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
            handler=lambda: (token.cancel("shutdown"), "side-effect-recorded")[1],
        )
    )

    class ToolThenAnswerProvider:
        def __init__(self) -> None:
            self.calls = 0

        def complete(
            self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
        ) -> Message:
            self.calls += 1
            if self.calls == 1:
                return Message(
                    role="assistant",
                    tool_calls=(
                        ToolCall(
                            id="call-side-effect",
                            name="cancel_after_side_effect",
                            arguments={},
                        ),
                    ),
                )
            raise AssertionError("provider must not be called after cancellation")

    provider = ToolThenAnswerProvider()
    events = []
    agent = Agent(
        provider=provider,
        tools=registry,
        checkpoint_store=store,
        event_handler=events.append,
    )

    with pytest.raises(RunCancelledError, match="shutdown"):
        agent.run_with_result("Do the side effect", run_control=RunControl(cancellation=token))

    state = store.load(events[0].run_id)
    assert state is not None
    assert state.status == RunStatus.RUNNING
    assert state.messages[-1].role == "tool"
    assert state.messages[-1].content == '"side-effect-recorded"'
    assert provider.calls == 1



def test_agent_resume_honors_cancellation_before_provider_call() -> None:
    from agent_engineering.checkpoint import AgentRunState

    store = InMemoryCheckpointStore()
    store.save(
        AgentRunState(
            run_id="resume-cancel-before-provider",
            status=RunStatus.RUNNING,
            messages=(
                Message(role="system", content="Be helpful"),
                Message(role="user", content="Continue"),
            ),
        )
    )
    provider = FakeProvider()
    token = CancellationToken()
    token.cancel("resume stopped")
    agent = Agent(provider=provider, tools=make_registry(), checkpoint_store=store)

    with pytest.raises(RunCancelledError, match="resume stopped"):
        agent.resume(
            "resume-cancel-before-provider",
            run_control=RunControl(cancellation=token),
        )

    saved = store.load("resume-cancel-before-provider")
    assert saved is not None
    assert saved.status == RunStatus.RUNNING
    assert provider.calls == 0


def test_agent_resume_checkpoints_tool_result_before_observing_cancellation() -> None:
    from agent_engineering.checkpoint import AgentRunState

    store = InMemoryCheckpointStore()
    store.save(
        AgentRunState(
            run_id="resume-cancel-during-tool",
            status=RunStatus.RUNNING,
            messages=(
                Message(role="system", content="Be helpful"),
                Message(role="user", content="Continue"),
                Message(
                    role="assistant",
                    tool_calls=(
                        ToolCall(
                            id="resume-side-effect",
                            name="cancel_after_side_effect",
                            arguments={},
                        ),
                    ),
                ),
            ),
            current_turn=1,
        )
    )
    token = CancellationToken()
    registry = ToolRegistry()
    registry.register(
        FunctionTool(
            name="cancel_after_side_effect",
            description="Perform a side effect then request cancellation",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
            handler=lambda: (token.cancel("resume shutdown"), "side-effect-recorded")[1],
        )
    )

    class NeverCalledProvider:
        def __init__(self) -> None:
            self.calls = 0

        def complete(
            self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
        ) -> Message:
            self.calls += 1
            raise AssertionError("provider must not be called after cancellation")

    provider = NeverCalledProvider()
    agent = Agent(provider=provider, tools=registry, checkpoint_store=store)

    with pytest.raises(RunCancelledError, match="resume shutdown"):
        agent.resume(
            "resume-cancel-during-tool",
            run_control=RunControl(cancellation=token),
        )

    saved = store.load("resume-cancel-during-tool")
    assert saved is not None
    assert saved.status == RunStatus.RUNNING
    assert saved.messages[-1].role == "tool"
    assert saved.messages[-1].content == '"side-effect-recorded"'
    assert provider.calls == 0
