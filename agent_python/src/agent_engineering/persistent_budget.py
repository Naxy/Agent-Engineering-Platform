"""Explicit, fail-closed admission for opt-in Agent Runtime provider calls."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from agent_engineering.budget_models import (
    BudgetAmounts,
    BudgetReadScope,
    BudgetUsage,
    usd_to_units,
)
from agent_engineering.budget_store import SQLiteBudgetStore
from agent_engineering.checkpoint import CheckpointLeaseRejected
from agent_engineering.execution import has_sqlite_worker_lease_context
from agent_engineering.model_pricing import ModelPrice
from agent_engineering.models import Message
from agent_engineering.provider import AsyncLLMProvider, LLMProvider, ProviderError
from agent_engineering.runtime_control import RunControl
from agent_engineering.token_usage import TokenUsage


class PersistentBudgetOutcomeUnknown(RuntimeError):
    """A Provider attempt needs reconciliation before the caller can proceed."""


@dataclass(frozen=True, slots=True)
class PersistentBudgetRuntime:
    """Host-authorized budget binding and estimates for one configured Provider."""

    store: SQLiteBudgetStore
    scope: BudgetReadScope
    account_for_run: Callable[[str], str]
    price: ModelPrice
    input_tokens: int
    output_tokens: int
    scope_for_run: Callable[[str], BudgetReadScope] | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.scope, BudgetReadScope) or not isinstance(self.price, ModelPrice)
            or not isinstance(self.store, SQLiteBudgetStore) or not callable(self.account_for_run)
            or (self.scope_for_run is not None and not callable(self.scope_for_run))
        ):
            raise ValueError("persistent budget requires a trusted binding and explicit price")
        if min(self.estimate.input_tokens, self.estimate.output_tokens) < 1:
            raise ValueError("persistent budget requires positive token estimates")

    @property
    def estimate(self) -> BudgetAmounts:
        # Validate counts before feeding them to pricing.
        amounts = BudgetAmounts(1, self.input_tokens, self.output_tokens)
        cost = self.price.calculate(
            None, input_estimate=amounts.input_tokens, output_estimate=amounts.output_tokens,
        )
        return BudgetAmounts(1, amounts.input_tokens, amounts.output_tokens, usd_to_units(
            cost.total_usd,
        ))

    def _scope(self, run_id: str) -> BudgetReadScope:
        scope = self.scope if self.scope_for_run is None else self.scope_for_run(run_id)
        if not isinstance(scope, BudgetReadScope):
            raise ValueError("host budget scope resolver returned an invalid scope")
        return scope

    def _admit(
        self, run_id: str, route: str, turn: int | str, require_worker: bool,
        *, scope: BudgetReadScope | None = None,
    ) -> str:
        fenced = has_sqlite_worker_lease_context()
        if require_worker and not fenced:
            raise CheckpointLeaseRejected("persistent budget requires a SQLite Worker lease")
        authorized_scope = self._scope(run_id) if scope is None else scope
        payload = json.dumps((run_id, route, turn), ensure_ascii=True)
        attempt_id = hashlib.sha256(payload.encode("ascii")).hexdigest()
        self.store.reserve(
            authorized_scope, attempt_id, self.account_for_run(run_id), self.estimate,
            run_id=run_id if fenced else None, provider_attempt_id=attempt_id,
        )
        if not self.store.begin_dispatch(
            authorized_scope, attempt_id, operation_id=f"go:{attempt_id}",
        ):
            raise PersistentBudgetOutcomeUnknown("provider attempt was already dispatched")
        return attempt_id

    def _settle(
        self, attempt_id: str, usage: TokenUsage | None, *, scope: BudgetReadScope | None = None,
    ) -> bool:
        actual = BudgetUsage(model_requests=1)
        if usage is not None and not usage.invalid_fields:
            cost = self.price.calculate(usage)
            actual = BudgetUsage(
                1, usage.input_tokens, usage.output_tokens,
                None if cost.estimated else usd_to_units(cost.total_usd),
            )
        self.store.settle(
            self.scope if scope is None else scope, attempt_id, actual,
            operation_id=f"settle:{attempt_id}",
        )
        return actual.cost_units is not None

    @staticmethod
    def _guard(guard: Callable[[], None] | None, run_control: RunControl | None) -> None:
        if guard is not None:
            guard()
        if run_control is not None:
            run_control.check()

    def complete(
        self, provider: LLMProvider, messages: Sequence[Message], tools: Sequence[dict[str, Any]],
        *, run_id: str, route: str, turn: int | str, require_worker: bool = False,
        guard: Callable[[], None] | None = None, run_control: RunControl | None = None,
    ) -> Message:
        self._guard(guard, run_control)
        scope = self._scope(run_id)
        attempt_id = self._admit(run_id, route, turn, require_worker, scope=scope)
        self._guard(guard, run_control)
        try:
            response = provider.complete(messages, tools)
        except ProviderError as error:
            self._settle(attempt_id, error.usage, scope=scope)
            raise
        if not self._settle(attempt_id, getattr(response, "usage", None), scope=scope):
            raise PersistentBudgetOutcomeUnknown("provider usage requires reconciliation")
        return response

    async def complete_async(
        self, provider: AsyncLLMProvider, messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
        *, run_id: str, turn: int, require_worker: bool, guard: Callable[[], None] | None = None,
        run_control: RunControl | None = None,
    ) -> Message:
        self._guard(guard, run_control)
        scope = self._scope(run_id)
        attempt_id = await asyncio.to_thread(
            self._admit, run_id, "agent", turn, require_worker, scope=scope,
        )
        self._guard(guard, run_control)
        try:
            response = await provider.complete(messages, tools)
        except ProviderError as error:
            await asyncio.to_thread(self._settle, attempt_id, error.usage, scope=scope)
            raise
        usage = getattr(response, "usage", None)
        settled = await asyncio.to_thread(self._settle, attempt_id, usage, scope=scope)
        if not settled:
            raise PersistentBudgetOutcomeUnknown("provider usage requires reconciliation")
        return response


_summary_budget: ContextVar[tuple[PersistentBudgetRuntime, str, int, bool] | None] = ContextVar(
    "summary_budget", default=None,
)


@contextmanager
def context_summary_budget(
    budget: PersistentBudgetRuntime | None, run_id: str, turn: int, require_worker: bool,
) -> Iterator[None]:
    token = _summary_budget.set(
        (budget, run_id, turn, require_worker) if budget is not None else None,
    )
    try:
        yield
    finally:
        _summary_budget.reset(token)


def complete_summary(provider: LLMProvider, messages: Sequence[Message]) -> Message:
    context = _summary_budget.get()
    if context is None:
        return provider.complete(messages, tools=())
    budget, run_id, turn, require_worker = context
    return budget.complete(
        provider, messages, (), run_id=run_id, route="summary", turn=turn,
        require_worker=require_worker,
    )
