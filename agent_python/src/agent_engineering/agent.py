"""A small, framework-free Agent loop with observable run lifecycle."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Collection
from typing import Any
from uuid import uuid4

from agent_engineering.checkpoint import AgentRunState, CheckpointStore, RunStatus
from agent_engineering.models import Message
from agent_engineering.provider import LLMProvider
from agent_engineering.runtime import AgentEvent, AgentEventType, AgentRunResult
from agent_engineering.tools import ToolRegistry

logger = logging.getLogger(__name__)
EventHandler = Callable[[AgentEvent], None]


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
        # Validate the policy at construction time, not after a model requests a tool.
        self.tools.schemas(self.allowed_tools)

    def run(self, user_input: str) -> str:
        """Run the Agent and return only its final text, preserving the original API."""
        return self.run_with_result(user_input).output

    def run_with_result(self, user_input: str) -> AgentRunResult:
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
                started_at = time.perf_counter()
                self._emit(run_id, AgentEventType.MODEL_REQUEST_STARTED, turn=turn)
                response = self.provider.complete(
                    messages,
                    self.tools.schemas(self.allowed_tools),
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
                        result: Any = self.tools.execute(
                            call.name,
                            call.arguments,
                            allowed_names=self.allowed_tools,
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
            version=previous.version if previous else 0,
            created_at=previous.created_at if previous else AgentRunState(
                run_id=run_id,
                status=status,
                messages=tuple(messages),
            ).created_at,
        )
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
    ) -> None:
        if self.event_handler is None:
            return
        event = AgentEvent.create(
            run_id=run_id,
            event_type=event_type,
            turn=turn,
            tool_name=tool_name,
            duration_ms=duration_ms,
            error_type=error_type,
        )
        try:
            self.event_handler(event)
        except Exception as exc:
            # Observability integrations must not change Agent execution semantics.
            logger.warning("Agent event handler failed: error_type=%s", type(exc).__name__)
