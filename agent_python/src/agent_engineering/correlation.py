"""Context-local correlation metadata shared by logging and instrumentation."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from typing import Any, TypeVar

T = TypeVar("T")

_ALLOWED_FIELDS = frozenset(
    {"correlation_id", "trace_id", "span_id", "parent_span_id", "run_id",
     "plan_id", "task_id", "worker_id", "fencing_token", "tool_name", "turn",
     "duration_ms", "status", "task_status", "error_type", "estimated_tokens",
     "budget_tokens", "retained_messages", "dropped_messages", "compacted_messages"}
)
_CONTEXT: ContextVar[dict[str, object] | None] = ContextVar(
    "agent_correlation_context", default=None
)


def _safe_fields(fields: dict[str, Any]) -> dict[str, object]:
    safe: dict[str, object] = {}
    for key, value in fields.items():
        if key not in _ALLOWED_FIELDS:
            continue
        if isinstance(value, str) and value and len(value) <= 128:
            safe[key] = value
        elif key == "fencing_token" and isinstance(value, int) and not isinstance(value, bool):
            safe[key] = value
    return safe


@contextmanager
def correlation_context(**fields: Any) -> Iterator[None]:
    """Bind allowlisted correlation identifiers and restore the prior scope."""
    current = _CONTEXT.get() or {}
    token = _CONTEXT.set({**current, **_safe_fields(fields)})
    try:
        yield
    finally:
        _CONTEXT.reset(token)


def current_correlation_context() -> dict[str, object]:
    """Return a defensive copy of the current correlation metadata."""
    return dict(_CONTEXT.get() or {})


def run_with_correlation_context(
    callback: Callable[..., T], *args: Any, **kwargs: Any
) -> T:
    """Run a callback in a snapshot of the caller's ContextVar context.

    Use this wrapper when submitting work to a raw thread or executor: Python does
    not automatically propagate ContextVars to newly-created threads.
    """
    context = copy_context()
    return context.run(callback, *args, **kwargs)


def submit_with_correlation_context(
    executor: Any, callback: Callable[..., T], *args: Any, **kwargs: Any
):
    """Submit work with the caller's current correlation context copied safely."""
    context = copy_context()
    return executor.submit(context.run, callback, *args, **kwargs)
