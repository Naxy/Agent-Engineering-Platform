"""Privacy-conscious structured logging helpers built on the standard library."""

from __future__ import annotations

import logging
import math
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_CONTEXT: ContextVar[dict[str, object] | None] = ContextVar("agent_log_context", default=None)
_ALLOWED_FIELDS = frozenset(
    {
        "run_id",
        "trace_id",
        "plan_id",
        "task_id",
        "worker_id",
        "tool_name",
        "turn",
        "duration_ms",
        "status",
        "task_status",
        "error_type",
        "fencing_token",
        "estimated_tokens",
        "budget_tokens",
        "retained_messages",
        "dropped_messages",
        "compacted_messages",
    }
)
_SENSITIVE_FIELDS = frozenset(
    {
        "api_key",
        "authorization",
        "password",
        "secret",
        "token",
        "prompt",
        "message",
        "content",
        "input",
        "output",
        "arguments",
        "result",
        "email",
        "phone",
    }
)


def _safe_fields(fields: dict[str, Any]) -> dict[str, object]:
    safe: dict[str, object] = {}
    for key, value in fields.items():
        if key in _SENSITIVE_FIELDS or key not in _ALLOWED_FIELDS:
            continue
        if value is None or isinstance(value, (str, int, bool)):
            safe[key] = value[:128] if isinstance(value, str) else value
        elif isinstance(value, float) and math.isfinite(value):
            safe[key] = value
    return safe


@contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    """Bind allowlisted correlation fields to the current execution context."""
    current = _CONTEXT.get() or {}
    token = _CONTEXT.set({**current, **_safe_fields(fields)})
    try:
        yield
    finally:
        _CONTEXT.reset(token)


def log_event(
    logger: logging.Logger,
    level: int,
    event_type: str,
    **fields: Any,
) -> bool:
    """Emit one structured LogRecord; unsafe fields are omitted and failures are ignored.

    Structured values are exposed as LogRecord attributes for JSON or other formatters.
    This helper deliberately does not configure handlers or mutate global logging state.
    """
    if not isinstance(event_type, str) or not event_type or len(event_type) > 128:
        raise ValueError("event_type must be a non-empty string of at most 128 characters")
    payload = {"event_type": event_type, **(_CONTEXT.get() or {}), **_safe_fields(fields)}
    try:
        logger.log(level, event_type, extra=payload)
    except Exception:
        # Logging is an observability side channel and must not break business execution.
        return False
    return True
