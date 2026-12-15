"""Run-scoped budget context for durable Coding Agent provider calls."""

from __future__ import annotations

from contextvars import ContextVar, Token
from threading import Lock
from typing import Any

from agent_engineering.models import Message
from agent_engineering.provider import LLMProvider

_current_coding_run: ContextVar[str | None] = ContextVar("current_coding_run", default=None)


def bind_coding_run(run_id: str) -> Token:
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("Coding Agent budget context requires a durable run ID")
    return _current_coding_run.set(run_id)


def reset_coding_run(token: Token) -> None:
    _current_coding_run.reset(token)


class BudgetedCodingProvider:
    """Charge planner and patch-generation model calls to the durable coding run."""

    def __init__(self, provider: LLMProvider, budget_runtime: Any) -> None:
        self.provider = provider
        self.budget_runtime = budget_runtime
        self._lock = Lock()
        self._turns: dict[str, int] = {}

    def complete(self, messages, tools=()) -> Message:
        run_id = _current_coding_run.get()
        if run_id is None:
            raise RuntimeError("Coding Agent provider call is missing its durable run context")
        with self._lock:
            turn = self._turns.get(run_id, 0) + 1
            self._turns[run_id] = turn
        return self.budget_runtime.complete(
            self.provider, messages, tools, run_id=run_id, route="coding_agent",
            turn=turn, require_worker=False,
        )
