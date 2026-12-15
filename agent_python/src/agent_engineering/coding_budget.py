"""Run-scoped budget context for durable Coding Agent provider calls."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import Iterator
from typing import Any

from agent_engineering.models import Message
from agent_engineering.provider import LLMProvider

_CODING_BUDGET_CONTEXT: ContextVar[tuple[str, str, str] | None] = ContextVar(
    "coding_budget_context", default=None,
)


@contextmanager
def coding_budget_context(run_id: str, route: str, turn: str) -> Iterator[None]:
    if not all(isinstance(value, str) and value for value in (run_id, route, turn)):
        raise ValueError("Coding Agent budget context requires run, route and turn identifiers")
    token = _CODING_BUDGET_CONTEXT.set((run_id, route, turn))
    try:
        yield
    finally:
        _CODING_BUDGET_CONTEXT.reset(token)


class BudgetedCodingProvider:
    """Charge planner and patch-generation calls to a durable run/operation identity."""

    def __init__(self, provider: LLMProvider, budget_runtime: Any) -> None:
        self.provider = provider
        self.budget_runtime = budget_runtime

    def complete(self, messages, tools=()) -> Message:
        context = _CODING_BUDGET_CONTEXT.get()
        if context is None:
            raise RuntimeError("Coding Agent provider call is missing its durable budget context")
        run_id, route, turn = context
        return self.budget_runtime.complete(
            self.provider, messages, tools, run_id=run_id, route=route,
            turn=turn, require_worker=False,
        )
