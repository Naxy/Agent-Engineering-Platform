"""Thread-safe resource budgets with reservation and post-call settlement.

Budgets are process-local primitives. They can be shared by Agents in one
process, but do not coordinate independent hosts or survive process restarts.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from decimal import Decimal

from agent_engineering.token_usage import TokenUsage

_DIMENSIONS = (
    "model_requests",
    "input_tokens",
    "output_tokens",
    "cost_usd",
)


def _validate_non_negative_int(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


def _validate_non_negative_number(name: str, value: float) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite non-negative number")


@dataclass(frozen=True, slots=True)
class ResourceBudgetPolicy:
    """Optional upper bounds for one shared execution budget."""

    max_model_requests: int | None = None
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None
    max_cost_usd: float | None = None

    def __post_init__(self) -> None:
        for name in ("max_model_requests", "max_input_tokens", "max_output_tokens"):
            value = getattr(self, name)
            if value is not None:
                _validate_non_negative_int(name, value)
        if self.max_cost_usd is not None:
            _validate_non_negative_number("max_cost_usd", self.max_cost_usd)


@dataclass(frozen=True, slots=True)
class ResourceUsage:
    """Estimated or actual consumption for a set of model requests."""

    model_requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    def __post_init__(self) -> None:
        _validate_non_negative_int("model_requests", self.model_requests)
        _validate_non_negative_int("input_tokens", self.input_tokens)
        _validate_non_negative_int("output_tokens", self.output_tokens)
        _validate_non_negative_number("cost_usd", self.cost_usd)

    def _plus(self, other: ResourceUsage) -> ResourceUsage:
        return ResourceUsage(
            model_requests=self.model_requests + other.model_requests,
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cost_usd=float(Decimal(str(self.cost_usd)) + Decimal(str(other.cost_usd))),
        )

    def _minus(self, other: ResourceUsage) -> ResourceUsage:
        return ResourceUsage(
            model_requests=max(0, self.model_requests - other.model_requests),
            input_tokens=max(0, self.input_tokens - other.input_tokens),
            output_tokens=max(0, self.output_tokens - other.output_tokens),
            cost_usd=float(
                max(Decimal("0"), Decimal(str(self.cost_usd)) - Decimal(str(other.cost_usd)))
            ),
        )


@dataclass(frozen=True, slots=True)
class ResourceBudgetRemaining:
    """Remaining allowance; None means that dimension is unbounded."""

    model_requests: int | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None


@dataclass(frozen=True, slots=True)
class ResourceBudgetSnapshot:
    """Immutable view of committed, reserved, remaining, and exceeded budget."""

    usage: ResourceUsage
    reserved: ResourceUsage
    remaining: ResourceBudgetRemaining
    exceeded: tuple[str, ...]
    unknown_input_requests: int = 0
    unknown_output_requests: int = 0


class ResourceBudgetExceeded(RuntimeError):
    """Raised when a reservation would exceed a configured budget dimension."""

    def __init__(self, dimension: str, limit: int | float, attempted: int | float):
        self.dimension = dimension
        self.limit = limit
        self.attempted = attempted
        super().__init__(
            f"resource budget exceeded for {dimension}: "
            f"limit={limit}, attempted={attempted}"
        )


class ResourceBudget:
    """Atomically reserve estimated usage and settle actual usage.

    A reservation prevents concurrent callers from oversubscribing the same
    in-process budget. Settlement always records actual usage, even if it is
    higher than the estimate; such a provider overrun is visible in the
    snapshot and prevents subsequent reservations from exceeding the limit.
    """

    def __init__(self, policy: ResourceBudgetPolicy) -> None:
        if not isinstance(policy, ResourceBudgetPolicy):
            raise TypeError("policy must be a ResourceBudgetPolicy")
        self.policy = policy
        self._usage = ResourceUsage()
        self._reserved = ResourceUsage()
        self._unknown_input_requests = 0
        self._unknown_output_requests = 0
        self._lock = threading.RLock()

    def reserve(self, estimated: ResourceUsage) -> ResourceReservation:
        """Reserve estimated capacity before starting an external model request."""
        if not isinstance(estimated, ResourceUsage):
            raise TypeError("estimated must be a ResourceUsage")
        with self._lock:
            attempted = self._usage._plus(self._reserved)._plus(estimated)
            self._check_limits(attempted)
            self._reserved = self._reserved._plus(estimated)
        return ResourceReservation(self, estimated)

    def snapshot(self) -> ResourceBudgetSnapshot:
        """Return an immutable, internally consistent budget view."""
        with self._lock:
            remaining_values: dict[str, int | float | None] = {}
            exceeded: list[str] = []
            for dimension in _DIMENSIONS:
                limit = self._limit_for(dimension)
                used = getattr(self._usage, dimension)
                reserved = getattr(self._reserved, dimension)
                if limit is None:
                    remaining_values[dimension] = None
                else:
                    if dimension == "cost_usd":
                        remaining_values[dimension] = float(
                            max(
                                Decimal("0"),
                                Decimal(str(limit))
                                - Decimal(str(used))
                                - Decimal(str(reserved)),
                            )
                        )
                    else:
                        remaining_values[dimension] = max(0, limit - used - reserved)
                    if used > limit:
                        exceeded.append(dimension)
            return ResourceBudgetSnapshot(
                usage=self._usage,
                reserved=self._reserved,
                remaining=ResourceBudgetRemaining(**remaining_values),
                exceeded=tuple(exceeded),
                unknown_input_requests=self._unknown_input_requests,
                unknown_output_requests=self._unknown_output_requests,
            )

    def _limit_for(self, dimension: str) -> int | float | None:
        return getattr(self.policy, f"max_{dimension}")

    def _check_limits(self, attempted: ResourceUsage) -> None:
        for dimension in _DIMENSIONS:
            limit = self._limit_for(dimension)
            value = getattr(attempted, dimension)
            if limit is not None and value > limit:
                raise ResourceBudgetExceeded(dimension, limit, value)

    def _settle(
        self,
        estimate: ResourceUsage,
        actual: ResourceUsage,
        *,
        unknown_input: bool = False,
        unknown_output: bool = False,
    ) -> None:
        with self._lock:
            # Actual usage is authoritative. It must be recorded even when the
            # provider consumed more than estimated and crossed a budget limit.
            usage = self._usage._plus(actual)
            self._reserved = self._reserved._minus(estimate)
            self._usage = usage
            self._unknown_input_requests += unknown_input
            self._unknown_output_requests += unknown_output


class ResourceReservation:
    """A one-shot reservation that is settled or released exactly once."""

    def __init__(self, budget: ResourceBudget, estimate: ResourceUsage) -> None:
        self._budget = budget
        self.estimate = estimate
        self._active = True
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return self._active

    def settle(self, actual: ResourceUsage) -> ResourceBudgetSnapshot:
        """Replace the estimate with actual usage and return the resulting snapshot."""
        return self._settle(actual, unknown_input=False, unknown_output=False)

    def settle_model_request(
        self, usage: TokenUsage | None, *, cost_usd: float | None = None
    ) -> ResourceBudgetSnapshot:
        """Settle one attempted request, retaining estimates for unknown counts."""
        input_tokens = usage.input_tokens if usage is not None else None
        output_tokens = usage.output_tokens if usage is not None else None
        return self._settle(
            ResourceUsage(
                model_requests=1,
                input_tokens=self.estimate.input_tokens if input_tokens is None else input_tokens,
                output_tokens=(
                    self.estimate.output_tokens if output_tokens is None else output_tokens
                ),
                cost_usd=self.estimate.cost_usd if cost_usd is None else cost_usd,
            ),
            unknown_input=input_tokens is None,
            unknown_output=output_tokens is None,
        )

    def _settle(
        self, actual: ResourceUsage, *, unknown_input: bool, unknown_output: bool
    ) -> ResourceBudgetSnapshot:
        if not isinstance(actual, ResourceUsage):
            raise TypeError("actual must be a ResourceUsage")
        with self._lock:
            if not self._active:
                raise RuntimeError("resource reservation is no longer active")
            self._budget._settle(
                self.estimate, actual, unknown_input=unknown_input, unknown_output=unknown_output
            )
            self._active = False
        return self._budget.snapshot()

    def release(self) -> None:
        """Release unused capacity; repeated release calls are harmless."""
        with self._lock:
            if not self._active:
                return
            self._active = False
            self._budget._settle(self.estimate, ResourceUsage())
