"""Explicit per-model prices and process-local model cost accounting."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, DecimalException
from threading import Lock

from agent_engineering.token_usage import TokenUsage

_MILLION = Decimal(1_000_000)


def _rate(value: Decimal | str | int) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int)):
        raise ValueError("price must be a Decimal, decimal string, or integer")
    try:
        result = Decimal(value)
    except DecimalException as exc:
        raise ValueError("price must be a finite non-negative USD rate") from exc
    if not result.is_finite() or result < 0:
        raise ValueError("price must be a finite non-negative USD rate")
    return result


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """USD per one million input, output, and optionally cached input tokens."""

    input_usd: Decimal | str | int
    output_usd: Decimal | str | int
    cached_input_usd: Decimal | str | int | None = None

    def __post_init__(self) -> None:
        input_rate = _rate(self.input_usd)
        object.__setattr__(self, "input_usd", input_rate)
        object.__setattr__(self, "output_usd", _rate(self.output_usd))
        if self.cached_input_usd is not None:
            cached_rate = _rate(self.cached_input_usd)
            if cached_rate > input_rate:
                raise ValueError("cached input price cannot exceed input price")
            object.__setattr__(self, "cached_input_usd", cached_rate)

    def calculate(
        self,
        usage: TokenUsage | None,
        *,
        input_estimate: int = 0,
        output_estimate: int = 0,
    ) -> ModelCost:
        """Use estimates for missing counts and full rates for unverified discounts."""
        TokenUsage(input_tokens=input_estimate, output_tokens=output_estimate)
        usage = usage if usage is not None else TokenUsage()
        inputs = usage.input_tokens if usage.input_tokens is not None else input_estimate
        outputs = usage.output_tokens if usage.output_tokens is not None else output_estimate
        # A cached count is usable only when its reported parent is available.
        cached = (usage.cached_input_tokens or 0) if usage.input_tokens is not None else 0
        input_rate = Decimal(self.input_usd)
        cached_rate = (
            Decimal(self.cached_input_usd) if self.cached_input_usd is not None else input_rate
        )
        return ModelCost(
            input_usd=((inputs - cached) * input_rate + cached * cached_rate) / _MILLION,
            output_usd=outputs * Decimal(self.output_usd) / _MILLION,
            estimated=(
                usage.input_tokens is None
                or usage.output_tokens is None
                or (inputs > 0 and cached_rate < input_rate and usage.cached_input_tokens is None)
            ),
        )


@dataclass(frozen=True, slots=True)
class ModelCost:
    input_usd: Decimal
    output_usd: Decimal
    estimated: bool

    @property
    def total_usd(self) -> Decimal:
        return self.input_usd + self.output_usd


@dataclass(frozen=True, slots=True)
class ModelCostRecord:
    agent_id: str
    run_id: str
    turn: int
    model: str
    cost: ModelCost


class ModelCostLedger:
    """Thread-safe ledger. Share an instance for multi-Agent cost totals."""

    def __init__(self) -> None:
        self._records: list[ModelCostRecord] = []
        self._lock = Lock()

    def record(self, record: ModelCostRecord) -> None:
        with self._lock:
            self._records.append(record)

    def records(
        self, *, run_id: str | None = None, agent_id: str | None = None
    ) -> tuple[ModelCostRecord, ...]:
        with self._lock:
            return tuple(
                record for record in self._records
                if (run_id is None or record.run_id == run_id)
                and (agent_id is None or record.agent_id == agent_id)
            )

    def total_usd(self, *, run_id: str | None = None, agent_id: str | None = None) -> Decimal:
        return sum(
            (record.cost.total_usd for record in self.records(run_id=run_id, agent_id=agent_id)),
            Decimal(0),
        )
