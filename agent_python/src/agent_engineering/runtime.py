"""Runtime lifecycle events and result models."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum


class AgentEventType(StrEnum):
    RUN_STARTED = "run.started"
    MODEL_REQUEST_STARTED = "model.request.started"
    MODEL_RESPONSE_RECEIVED = "model.response.received"
    TOOL_CALL_REQUESTED = "tool.call.requested"
    TOOL_EXECUTION_STARTED = "tool.execution.started"
    TOOL_EXECUTION_COMPLETED = "tool.execution.completed"
    TOOL_EXECUTION_FAILED = "tool.execution.failed"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """A privacy-conscious event emitted during one Agent run."""

    run_id: str
    event_type: AgentEventType
    occurred_at: str
    turn: int | None = None
    tool_name: str | None = None
    duration_ms: float | None = None
    error_type: str | None = None

    @classmethod
    def create(
        cls,
        *,
        run_id: str,
        event_type: AgentEventType,
        turn: int | None = None,
        tool_name: str | None = None,
        duration_ms: float | None = None,
        error_type: str | None = None,
    ) -> AgentEvent:
        return cls(
            run_id=run_id,
            event_type=event_type,
            occurred_at=datetime.now(UTC).isoformat(),
            turn=turn,
            tool_name=tool_name,
            duration_ms=duration_ms,
            error_type=error_type,
        )


@dataclass(frozen=True, slots=True)
class AgentRunResult:
    """The final outcome and basic counters for one Agent run."""

    run_id: str
    output: str
    turns: int
    tool_calls: int
