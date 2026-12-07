"""A small, framework-free Agent loop with observable run lifecycle."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Collection
from typing import Any
from uuid import uuid4

from agent_engineering.checkpoint import (
    AgentRunState,
    CheckpointLeaseRejected,
    CheckpointStore,
    RunStatus,
    SQLiteFencedCheckpointStore,
)
from agent_engineering.context import ContextManager, ContextSummary
from agent_engineering.execution import (
    ExecutionLedger,
    ToolExecutionContext,
    ToolExecutionPreviouslyFailed,
    ToolExecutionRecord,
    ToolExecutionStatus,
    ToolOutcomeUnknown,
    default_execution_ledger,
    require_fenced_tool_ledger,
    require_sqlite_worker_lease,
)
from agent_engineering.metrics import MetricKind, MetricsRecorder, record_metric
from agent_engineering.models import Message
from agent_engineering.persistent_budget import PersistentBudgetRuntime, context_summary_budget
from agent_engineering.provider import LLMProvider
from agent_engineering.runtime import AgentEvent, AgentEventType, AgentRunResult
from agent_engineering.runtime_control import RunCancelledError, RunControl
from agent_engineering.structured_logging import log_event
from agent_engineering.summarization import ProviderContextSummarizer
from agent_engineering.tools import ToolRegistry
from agent_engineering.tracing import AgentTraceRecorder, TraceStore

logger = logging.getLogger(__name__)
EventHandler = Callable[[AgentEvent], None]


class RunGuardRejected(RuntimeError):
    """Raised when a worker no longer owns the run it is executing."""


class Agent:
    def __init__(
        self,
        *,
        provider: LLMProvider,
        tools: ToolRegistry,
        system_prompt: str = "You are a helpful assistant. Use tools when needed.",
        max_turns: int = 8,
        event_handler: EventHandler | None = None,
        allowed_tools: Collection[str] | None = None,
        checkpoint_store: CheckpointStore | None = None,
        execution_ledger: ExecutionLedger | None = None,
        context_manager: ContextManager | None = None,
        trace_store: TraceStore | None = None,
        metrics_recorder: MetricsRecorder | None = None,
        persistent_budget: PersistentBudgetRuntime | None = None,
        summary_budget: PersistentBudgetRuntime | None = None,
    ) -> None:
        if max_turns < 1:
            raise ValueError("max_turns must be at least 1")
        self.provider = provider
        self.tools = tools
        self.system_prompt = system_prompt
        self.max_turns = max_turns
        self.event_handler = event_handler
        self.allowed_tools = None if allowed_tools is None else frozenset(allowed_tools)
        self.checkpoint_store = checkpoint_store
        self.execution_ledger = (
            execution_ledger if execution_ledger is not None
            else default_execution_ledger(checkpoint_store)
        )
        self.context_manager = context_manager
        self.persistent_budget = persistent_budget
        self.summary_budget = summary_budget
        self.trace_recorder = AgentTraceRecorder(trace_store) if trace_store is not None else None
        self.metrics_recorder = metrics_recorder
        # Validate the policy at construction time, not after a model requests a tool.
        self.tools.schemas(self.allowed_tools)

    def run(self, user_input: str, *, run_control: RunControl | None = None) -> str:
        """Run the Agent and return only its final text, preserving the original API."""
        return self.run_with_result(user_input, run_control=run_control).output

    def run_with_result(
        self, user_input: str, *, run_control: RunControl | None = None
    ) -> AgentRunResult:
        """Run the Agent and return its output, run ID, and execution counters."""
        if not user_input.strip():
            raise ValueError("user_input must not be empty")

        run_id = str(uuid4())
        tool_call_count = 0
        messages = [
            Message(role="system", content=self.system_prompt),
            Message(role="user", content=user_input),
        ]
        checkpoint: AgentRunState | None = None
        context_summary: ContextSummary | None = None
        if self.checkpoint_store is not None:
            checkpoint = self.checkpoint_store.save(
                AgentRunState(
                    run_id=run_id,
                    status=RunStatus.RUNNING,
                    messages=tuple(messages),
                )
            )
        self._emit(run_id, AgentEventType.RUN_STARTED)

        try:
            for turn in range(1, self.max_turns + 1):
                if run_control is not None:
                    run_control.check()
                started_at = time.perf_counter()
                self._emit(run_id, AgentEventType.MODEL_REQUEST_STARTED, turn=turn)
                provider_messages, context_summary = self._provider_messages(
                    messages,
                    run_id=run_id,
                    turn=turn,
                    summary=context_summary,
                )
                if checkpoint is not None and context_summary != checkpoint.context_summary:
                    checkpoint = self._save_checkpoint(
                        checkpoint,
                        run_id=run_id,
                        messages=messages,
                        status=RunStatus.RUNNING,
                        current_turn=turn - 1,
                        tool_call_count=tool_call_count,
                        context_summary=context_summary,
                    )
                if run_control is not None:
                    run_control.check()
                response = self._complete_model(
                    provider_messages, run_id=run_id, turn=turn, run_control=run_control,
                )
                model_duration = (time.perf_counter() - started_at) * 1000
                self._emit(
                    run_id,
                    AgentEventType.MODEL_RESPONSE_RECEIVED,
                    turn=turn,
                    duration_ms=model_duration,
                )
                messages.append(response)
                checkpoint = self._save_checkpoint(
                    checkpoint,
                    run_id=run_id,
                    messages=messages,
                    status=RunStatus.RUNNING,
                    current_turn=turn,
                    tool_call_count=tool_call_count,
                )

                if not response.tool_calls:
                    output = response.content or ""
                    if run_control is not None:
                        run_control.check()
                    checkpoint = self._save_checkpoint(
                        checkpoint,
                        run_id=run_id,
                        messages=messages,
                        status=RunStatus.COMPLETED,
                        current_turn=turn,
                        tool_call_count=tool_call_count,
                        output=output,
                    )
                    self._emit(
                        run_id,
                        AgentEventType.RUN_COMPLETED,
                        turn=turn,
                    )
                    return AgentRunResult(
                        run_id=run_id,
                        output=output,
                        turns=turn,
                        tool_calls=tool_call_count,
                    )

                for call in response.tool_calls:
                    if run_control is not None:
                        run_control.check()
                    tool_call_count += 1
                    self._emit(
                        run_id,
                        AgentEventType.TOOL_CALL_REQUESTED,
                        turn=turn,
                        tool_name=call.name,
                    )
                    tool_started_at = time.perf_counter()
                    self._emit(
                        run_id,
                        AgentEventType.TOOL_EXECUTION_STARTED,
                        turn=turn,
                        tool_name=call.name,
                    )
                    try:
                        result: Any = self._execute_tool(
                            run_id, call.id, call.name, call.arguments
                        )
                        content = json.dumps(result, ensure_ascii=False, default=str)
                        duration_ms = (time.perf_counter() - tool_started_at) * 1000
                        logger.info(
                            "Tool execution completed: run_id=%s turn=%s name=%s duration_ms=%.2f",
                            run_id,
                            turn,
                            call.name,
                            duration_ms,
                        )
                        self._emit(
                            run_id,
                            AgentEventType.TOOL_EXECUTION_COMPLETED,
                            turn=turn,
                            tool_name=call.name,
                            duration_ms=duration_ms,
                        )
                    except (
                        ToolOutcomeUnknown,
                        ToolExecutionPreviouslyFailed,
                        RunGuardRejected,
                        CheckpointLeaseRejected,
                        RunCancelledError,
                    ):
                        raise
                    except Exception as exc:
                        content = json.dumps(
                            {"error": str(exc)}, ensure_ascii=False
                        )
                        duration_ms = (time.perf_counter() - tool_started_at) * 1000
                        logger.warning(
                            "Tool execution failed: run_id=%s turn=%s name=%s error_type=%s",
                            run_id,
                            turn,
                            call.name,
                            type(exc).__name__,
                        )
                        self._emit(
                            run_id,
                            AgentEventType.TOOL_EXECUTION_FAILED,
                            turn=turn,
                            tool_name=call.name,
                            duration_ms=duration_ms,
                            error_type=type(exc).__name__,
                        )
                    messages.append(
                        Message(
                            role="tool",
                            tool_call_id=call.id,
                            name=call.name,
                            content=content,
                        )
                    )
                    checkpoint = self._save_checkpoint(
                        checkpoint,
                        run_id=run_id,
                        messages=messages,
                        status=RunStatus.RUNNING,
                        current_turn=turn,
                        tool_call_count=tool_call_count,
                    )

            raise RuntimeError(f"agent exceeded maximum turns ({self.max_turns})")
        except (
            ToolOutcomeUnknown, ToolExecutionPreviouslyFailed, RunCancelledError,
            CheckpointLeaseRejected,
        ):
            # Keep the last durable checkpoint RUNNING so the run remains recoverable.
            raise
        except Exception as exc:
            self._save_checkpoint(
                checkpoint,
                run_id=run_id,
                messages=messages,
                status=RunStatus.FAILED,
                current_turn=turn if "turn" in locals() else 0,
                tool_call_count=tool_call_count,
            )
            self._emit(
                run_id,
                AgentEventType.RUN_FAILED,
                error_type=type(exc).__name__,
            )
            raise

    def initialize_run(self, user_input: str, *, run_id: str | None = None) -> str:
        """Persist the initial RUNNING checkpoint for a queue-submitted run."""
        if self.checkpoint_store is None:
            raise RuntimeError("initialize_run requires a configured checkpoint_store")
        if not user_input.strip():
            raise ValueError("user_input must not be empty")
        run_id = run_id or str(uuid4())
        existing = self.checkpoint_store.load(run_id)
        if existing is not None:
            original_input = next(
                (
                    message.content
                    for message in existing.messages
                    if message.role == "user"
                ),
                None,
            )
            if original_input != user_input:
                raise ValueError(f"run_id already exists with different input: {run_id}")
            if existing.status == RunStatus.RUNNING:
                return run_id
            raise ValueError(
                f"run already exists and is not RUNNING: {run_id} ({existing.status.value})"
            )
        self.checkpoint_store.save(
            AgentRunState(
                run_id=run_id,
                status=RunStatus.RUNNING,
                messages=(
                    Message(role="system", content=self.system_prompt),
                    Message(role="user", content=user_input),
                ),
            )
        )
        return run_id

    def resume(
        self,
        run_id: str,
        *,
        run_guard: Callable[[], None] | None = None,
        run_control: RunControl | None = None,
    ) -> AgentRunResult:
        """Resume a RUNNING run from its latest durable checkpoint.

        A supplied run_guard is checked before model/tool work and checkpoint writes.
        Worker runtimes use it to stop a worker after lease ownership is lost.
        A supplied run_control adds cooperative cancellation and deadline checks.
        """
        if self.checkpoint_store is None:
            raise RuntimeError("resume requires a configured checkpoint_store")
        if self.persistent_budget is not None and run_guard is not None:
            if not isinstance(self.checkpoint_store, SQLiteFencedCheckpointStore):
                raise CheckpointLeaseRejected("budget requires fenced worker checkpoints")
            require_sqlite_worker_lease(self.checkpoint_store.database)
        state = self.checkpoint_store.load(run_id)
        if state is None:
            raise LookupError(f"checkpoint not found: {run_id}")
        if state.status != RunStatus.RUNNING:
            raise ValueError(
                f"only RUNNING runs can be resumed; {run_id} is {state.status.value}"
            )

        importer = getattr(self.provider, "import_state", None)
        if state.provider_state:
            if importer is None:
                raise TypeError(
                    "checkpoint contains provider state but provider cannot import it"
                )
            importer(state.provider_state)

        if run_guard is not None:
            run_guard()
        if run_control is not None:
            run_control.check()
        messages = list(state.messages)
        current_turn = state.current_turn
        tool_call_count = state.tool_call_count
        checkpoint = state
        context_summary = state.context_summary
        self._emit(run_id, AgentEventType.RUN_STARTED)

        try:
            # A crash may occur after the assistant's tool-call response was
            # checkpointed and after only some tool results were committed.
            pending_response = next(
                (
                    message
                    for message in reversed(messages)
                    if message.role == "assistant" and message.tool_calls
                ),
                None,
            )
            if pending_response is not None:
                completed_ids = {
                    message.tool_call_id
                    for message in messages
                    if message.role == "tool" and message.tool_call_id
                }
                for call in pending_response.tool_calls:
                    if run_control is not None:
                        run_control.check()
                    if call.id in completed_ids:
                        continue
                    self._emit(
                        run_id,
                        AgentEventType.TOOL_CALL_REQUESTED,
                        turn=current_turn,
                        tool_name=call.name,
                    )
                    started_at = time.perf_counter()
                    self._emit(
                        run_id,
                        AgentEventType.TOOL_EXECUTION_STARTED,
                        turn=current_turn,
                        tool_name=call.name,
                    )
                    tool_call_count += 1
                    try:
                        if run_guard is not None:
                            run_guard()
                        if run_control is not None:
                            run_control.check()
                        result = self._execute_tool(
                            run_id, call.id, call.name, call.arguments
                        )
                        content = json.dumps(result, ensure_ascii=False, default=str)
                        duration_ms = (time.perf_counter() - started_at) * 1000
                        self._emit(
                            run_id,
                            AgentEventType.TOOL_EXECUTION_COMPLETED,
                            turn=current_turn,
                            tool_name=call.name,
                            duration_ms=duration_ms,
                        )
                    except (
                        ToolOutcomeUnknown,
                        ToolExecutionPreviouslyFailed,
                        RunGuardRejected,
                        CheckpointLeaseRejected,
                        RunCancelledError,
                    ):
                        raise
                    except Exception as exc:
                        content = json.dumps({"error": str(exc)}, ensure_ascii=False)
                        duration_ms = (time.perf_counter() - started_at) * 1000
                        self._emit(
                            run_id,
                            AgentEventType.TOOL_EXECUTION_FAILED,
                            turn=current_turn,
                            tool_name=call.name,
                            duration_ms=duration_ms,
                            error_type=type(exc).__name__,
                        )
                    messages.append(
                        Message(
                            role="tool",
                            tool_call_id=call.id,
                            name=call.name,
                            content=content,
                        )
                    )
                    checkpoint = self._save_checkpoint(
                        checkpoint,
                        run_id=run_id,
                        messages=messages,
                        status=RunStatus.RUNNING,
                        current_turn=current_turn,
                        tool_call_count=tool_call_count,
                        run_guard=run_guard,
                    )

            # A RUNNING checkpoint can exist in the tiny interval after the
            # final assistant response was stored but before COMPLETED was stored.
            if messages and messages[-1].role == "assistant" and not messages[-1].tool_calls:
                output = messages[-1].content or ""
                if run_control is not None:
                    run_control.check()
                self._save_checkpoint(
                    checkpoint,
                    run_id=run_id,
                    messages=messages,
                    status=RunStatus.COMPLETED,
                    current_turn=current_turn,
                    tool_call_count=tool_call_count,
                    output=output,
                    run_guard=run_guard,
                )
                self._emit(run_id, AgentEventType.RUN_COMPLETED, turn=current_turn)
                return AgentRunResult(
                    run_id=run_id,
                    output=output,
                    turns=current_turn,
                    tool_calls=tool_call_count,
                )

            for turn in range(current_turn + 1, self.max_turns + 1):
                if run_control is not None:
                    run_control.check()
                started_at = time.perf_counter()
                self._emit(run_id, AgentEventType.MODEL_REQUEST_STARTED, turn=turn)
                if run_guard is not None:
                    run_guard()
                if run_control is not None:
                    run_control.check()
                provider_messages, context_summary = self._provider_messages(
                    messages,
                    run_id=run_id,
                    turn=turn,
                    summary=context_summary,
                    require_worker=run_guard is not None,
                )
                if context_summary != checkpoint.context_summary:
                    checkpoint = self._save_checkpoint(
                        checkpoint,
                        run_id=run_id,
                        messages=messages,
                        status=RunStatus.RUNNING,
                        current_turn=turn - 1,
                        tool_call_count=tool_call_count,
                        context_summary=context_summary,
                        run_guard=run_guard,
                    )
                if run_control is not None:
                    run_control.check()
                response = self._complete_model(
                    provider_messages, run_id=run_id, turn=turn,
                    run_guard=run_guard, run_control=run_control,
                )
                self._emit(
                    run_id,
                    AgentEventType.MODEL_RESPONSE_RECEIVED,
                    turn=turn,
                    duration_ms=(time.perf_counter() - started_at) * 1000,
                )
                messages.append(response)
                checkpoint = self._save_checkpoint(
                    checkpoint,
                    run_id=run_id,
                    messages=messages,
                    status=RunStatus.RUNNING,
                    current_turn=turn,
                    tool_call_count=tool_call_count,
                    run_guard=run_guard,
                )
                if not response.tool_calls:
                    output = response.content or ""
                    if run_control is not None:
                        run_control.check()
                    self._save_checkpoint(
                        checkpoint,
                        run_id=run_id,
                        messages=messages,
                        status=RunStatus.COMPLETED,
                        current_turn=turn,
                        tool_call_count=tool_call_count,
                        output=output,
                        run_guard=run_guard,
                    )
                    self._emit(run_id, AgentEventType.RUN_COMPLETED, turn=turn)
                    return AgentRunResult(
                        run_id=run_id,
                        output=output,
                        turns=turn,
                        tool_calls=tool_call_count,
                    )

                for call in response.tool_calls:
                    if run_control is not None:
                        run_control.check()
                    self._emit(
                        run_id,
                        AgentEventType.TOOL_CALL_REQUESTED,
                        turn=turn,
                        tool_name=call.name,
                    )
                    started_at = time.perf_counter()
                    self._emit(
                        run_id,
                        AgentEventType.TOOL_EXECUTION_STARTED,
                        turn=turn,
                        tool_name=call.name,
                    )
                    tool_call_count += 1
                    try:
                        if run_guard is not None:
                            run_guard()
                        if run_control is not None:
                            run_control.check()
                        result = self._execute_tool(
                            run_id, call.id, call.name, call.arguments
                        )
                        content = json.dumps(result, ensure_ascii=False, default=str)
                        duration_ms = (time.perf_counter() - started_at) * 1000
                        self._emit(
                            run_id,
                            AgentEventType.TOOL_EXECUTION_COMPLETED,
                            turn=turn,
                            tool_name=call.name,
                            duration_ms=duration_ms,
                        )
                    except (
                        ToolOutcomeUnknown,
                        ToolExecutionPreviouslyFailed,
                        RunGuardRejected,
                        CheckpointLeaseRejected,
                        RunCancelledError,
                    ):
                        raise
                    except Exception as exc:
                        content = json.dumps({"error": str(exc)}, ensure_ascii=False)
                        duration_ms = (time.perf_counter() - started_at) * 1000
                        self._emit(
                            run_id,
                            AgentEventType.TOOL_EXECUTION_FAILED,
                            turn=turn,
                            tool_name=call.name,
                            duration_ms=duration_ms,
                            error_type=type(exc).__name__,
                        )
                    messages.append(
                        Message(
                            role="tool",
                            tool_call_id=call.id,
                            name=call.name,
                            content=content,
                        )
                    )
                    checkpoint = self._save_checkpoint(
                        checkpoint,
                        run_id=run_id,
                        messages=messages,
                        status=RunStatus.RUNNING,
                        current_turn=turn,
                        tool_call_count=tool_call_count,
                        run_guard=run_guard,
                    )

            raise RuntimeError(f"agent exceeded maximum turns ({self.max_turns})")
        except (
            ToolOutcomeUnknown,
            ToolExecutionPreviouslyFailed,
            RunGuardRejected,
            CheckpointLeaseRejected,
            RunCancelledError,
        ):
            raise
        except Exception as exc:
            self._save_checkpoint(
                checkpoint,
                run_id=run_id,
                messages=messages,
                status=RunStatus.FAILED,
                current_turn=current_turn,
                tool_call_count=tool_call_count,
                run_guard=run_guard,
            )
            self._emit(
                run_id,
                AgentEventType.RUN_FAILED,
                error_type=type(exc).__name__,
            )
            raise

    def _complete_model(
        self, messages: list[Message], *, run_id: str, turn: int,
        run_guard: Callable[[], None] | None = None, run_control: RunControl | None = None,
    ) -> Message:
        tools = self.tools.schemas(self.allowed_tools)
        if self.persistent_budget is None:
            return self.provider.complete(messages, tools)
        return self.persistent_budget.complete(
            self.provider, messages, tools, run_id=run_id, route="agent", turn=turn,
            require_worker=run_guard is not None, guard=run_guard, run_control=run_control,
        )

    def _provider_messages(
        self,
        messages: list[Message],
        *,
        run_id: str,
        turn: int,
        summary: ContextSummary | None = None,
        require_worker: bool = False,
    ) -> tuple[list[Message], ContextSummary | None]:
        """Build a bounded provider view and return updated durable summary state."""
        if self.context_manager is None:
            return messages, summary
        if self.persistent_budget is not None and type(self.context_manager) is not ContextManager:
            raise ValueError("persistent budget requires the built-in context manager")
        if self.persistent_budget is not None and self.context_manager.summarizer is not None:
            if (
                type(self.context_manager.summarizer) is not ProviderContextSummarizer
                or self.summary_budget is None
                or self.summary_budget.scope != self.persistent_budget.scope
                or self.summary_budget.store is not self.persistent_budget.store
            ):
                raise ValueError("persistent budget requires an authorized provider summary budget")
        with context_summary_budget(self.summary_budget, run_id, turn, require_worker):
            result = self.context_manager.build(messages, summary=summary)
        self._emit(
            run_id,
            AgentEventType.CONTEXT_BUILT,
            turn=turn,
            estimated_tokens=result.estimated_tokens,
            budget_tokens=result.budget_tokens,
            retained_messages=result.retained_messages,
            dropped_messages=result.dropped_messages,
            compacted_messages=result.compacted_messages,
        )
        return list(result.messages), result.summary

    def _execute_tool(
        self, run_id: str, tool_call_id: str, name: str, arguments: dict[str, Any]
    ) -> Any:
        """Execute once per run/tool-call identity and replay a durable result on recovery."""
        require_fenced_tool_ledger(self.execution_ledger)
        context = ToolExecutionContext.create(run_id, tool_call_id)
        external = self.tools.external_binding(name, arguments, self.allowed_tools)
        if external is not None:
            external.require_checkpoint_store(self.checkpoint_store)
            return external.execute(context, name, arguments)
        requested = ToolExecutionRecord(
            run_id=run_id,
            tool_call_id=tool_call_id,
            idempotency_key=context.idempotency_key,
            tool_name=name,
            status=ToolExecutionStatus.RUNNING,
        )
        record, created = self.execution_ledger.start(requested)
        if not created:
            if record.status == ToolExecutionStatus.SUCCEEDED:
                return json.loads(record.result_content or "null")
            if record.status == ToolExecutionStatus.RUNNING:
                raise ToolOutcomeUnknown(
                    f"tool outcome is unknown for {name} ({tool_call_id}); "
                    "reconcile the external side effect before retrying"
                )
            raise ToolExecutionPreviouslyFailed(
                f"tool previously failed for {name} ({tool_call_id}); "
                "manual reconciliation is required"
            )

        try:
            result = self.tools.execute(
                name,
                arguments,
                allowed_names=self.allowed_tools,
                context=context,
            )
            serialized = json.dumps(result, ensure_ascii=False, default=str)
            self.execution_ledger.succeed(context.idempotency_key, serialized)
            return json.loads(serialized)
        except CheckpointLeaseRejected:
            raise
        except Exception as exc:
            self.execution_ledger.fail(context.idempotency_key, str(exc))
            raise

    def _save_checkpoint(
        self,
        previous: AgentRunState | None,
        *,
        run_id: str,
        messages: list[Message],
        status: RunStatus,
        current_turn: int,
        tool_call_count: int,
        output: str | None = None,
        context_summary: ContextSummary | None = None,
        run_guard: Callable[[], None] | None = None,
    ) -> AgentRunState | None:
        if self.checkpoint_store is None:
            return None
        state = AgentRunState(
            run_id=run_id,
            status=status,
            messages=tuple(messages),
            current_turn=current_turn,
            tool_call_count=tool_call_count,
            output=output,
            provider_state=self._export_provider_state(),
            context_summary=(
                context_summary if context_summary is not None
                else (previous.context_summary if previous else None)
            ),
            version=previous.version if previous else 0,
            created_at=previous.created_at if previous else AgentRunState(
                run_id=run_id,
                status=status,
                messages=tuple(messages),
            ).created_at,
        )
        if run_guard is not None:
            run_guard()
            if (self.persistent_budget is not None or self.tools.has_external_tools) and isinstance(
                self.checkpoint_store, SQLiteFencedCheckpointStore,
            ):
                lease = require_sqlite_worker_lease(self.checkpoint_store.database)
                return self.checkpoint_store.save_fenced(state, lease)
        return self.checkpoint_store.save(state)

    def _export_provider_state(self) -> dict[str, Any]:
        """Capture optional provider-specific continuation state in checkpoints."""
        exporter = getattr(self.provider, "export_state", None)
        if exporter is None:
            return {}
        state = exporter()
        if not isinstance(state, dict):
            raise TypeError("provider export_state() must return a dictionary")
        return state

    def _emit(
        self,
        run_id: str,
        event_type: AgentEventType,
        *,
        turn: int | None = None,
        tool_name: str | None = None,
        duration_ms: float | None = None,
        error_type: str | None = None,
        estimated_tokens: int | None = None,
        budget_tokens: int | None = None,
        retained_messages: int | None = None,
        dropped_messages: int | None = None,
        compacted_messages: int | None = None,
    ) -> None:
        event = AgentEvent.create(
            run_id=run_id,
            event_type=event_type,
            turn=turn,
            tool_name=tool_name,
            duration_ms=duration_ms,
            error_type=error_type,
            estimated_tokens=estimated_tokens,
            budget_tokens=budget_tokens,
            retained_messages=retained_messages,
            dropped_messages=dropped_messages,
            compacted_messages=compacted_messages,
        )
        log_event(
            logger,
            logging.DEBUG,
            event.event_type.value,
            run_id=event.run_id,
            turn=event.turn,
            tool_name=event.tool_name,
            duration_ms=event.duration_ms,
            error_type=event.error_type,
            estimated_tokens=event.estimated_tokens,
            budget_tokens=event.budget_tokens,
            retained_messages=event.retained_messages,
            dropped_messages=event.dropped_messages,
            compacted_messages=event.compacted_messages,
        )
        labels = {"event_type": event.event_type.value}
        record_metric(
            self.metrics_recorder, "agent.events", 1, labels=labels
        )
        if event.duration_ms is not None:
            record_metric(
                self.metrics_recorder,
                "agent.event.duration_ms",
                event.duration_ms,
                kind=MetricKind.OBSERVATION,
                labels=labels,
            )
        if event.estimated_tokens is not None:
            record_metric(
                self.metrics_recorder,
                "agent.context.estimated_tokens",
                event.estimated_tokens,
                kind=MetricKind.OBSERVATION,
            )
        if self.trace_recorder is not None:
            try:
                self.trace_recorder(event)
            except Exception as exc:
                # Trace persistence must never change Agent execution semantics.
                logger.warning("Agent trace recorder failed: error_type=%s", type(exc).__name__)
        if self.event_handler is not None:
            try:
                self.event_handler(event)
            except Exception as exc:
                # Observability integrations must not change Agent execution semantics.
                logger.warning("Agent event handler failed: error_type=%s", type(exc).__name__)
