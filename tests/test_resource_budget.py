from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_engineering.resource_budget import (
    ResourceBudget,
    ResourceBudgetExceeded,
    ResourceBudgetPolicy,
    ResourceBudgetRemaining,
    ResourceUsage,
)


def test_reservation_prevents_concurrent_oversubscription() -> None:
    budget = ResourceBudget(ResourceBudgetPolicy(max_model_requests=1))
    first = budget.reserve(ResourceUsage(model_requests=1))
    with pytest.raises(ResourceBudgetExceeded, match="model_requests"):
        budget.reserve(ResourceUsage(model_requests=1))
    assert budget.snapshot().reserved.model_requests == 1
    first.release()
    second = budget.reserve(ResourceUsage(model_requests=1))
    second.release()


def test_settlement_replaces_estimate_with_actual_usage() -> None:
    budget = ResourceBudget(
        ResourceBudgetPolicy(
            max_model_requests=2,
            max_input_tokens=1000,
            max_output_tokens=500,
            max_cost_usd=0.25,
        )
    )
    reservation = budget.reserve(
        ResourceUsage(
            model_requests=1,
            input_tokens=400,
            output_tokens=200,
            cost_usd=0.1,
        )
    )
    snapshot = reservation.settle(
        ResourceUsage(
            model_requests=1,
            input_tokens=350,
            output_tokens=120,
            cost_usd=0.08,
        )
    )
    assert snapshot.usage == ResourceUsage(1, 350, 120, 0.08)
    assert snapshot.reserved == ResourceUsage()
    assert snapshot.remaining == ResourceBudgetRemaining(1, 650, 380, 0.17)


def test_actual_provider_usage_is_recorded_even_when_it_exceeds_estimate() -> None:
    budget = ResourceBudget(ResourceBudgetPolicy(max_input_tokens=100))
    reservation = budget.reserve(ResourceUsage(model_requests=1, input_tokens=40))
    snapshot = reservation.settle(ResourceUsage(model_requests=1, input_tokens=120))
    assert snapshot.usage.input_tokens == 120
    assert snapshot.exceeded == ("input_tokens",)
    with pytest.raises(ResourceBudgetExceeded):
        budget.reserve(ResourceUsage(input_tokens=1))


def test_releasing_reservation_refunds_all_reserved_capacity() -> None:
    budget = ResourceBudget(ResourceBudgetPolicy(max_cost_usd=1.0))
    reservation = budget.reserve(ResourceUsage(model_requests=1, cost_usd=0.8))
    reservation.release()
    reservation.release()
    snapshot = budget.snapshot()
    assert snapshot.usage == ResourceUsage()
    assert snapshot.reserved == ResourceUsage()
    assert snapshot.remaining.cost_usd == 1.0
    assert not reservation.active


def test_reservation_can_only_be_settled_once() -> None:
    budget = ResourceBudget(ResourceBudgetPolicy(max_model_requests=2))
    reservation = budget.reserve(ResourceUsage(model_requests=1))
    reservation.settle(ResourceUsage(model_requests=1))
    with pytest.raises(RuntimeError, match="no longer active"):
        reservation.settle(ResourceUsage(model_requests=1))


def test_parallel_reservations_are_atomic() -> None:
    budget = ResourceBudget(ResourceBudgetPolicy(max_model_requests=10))

    def reserve_one(_: int) -> bool:
        try:
            reservation = budget.reserve(ResourceUsage(model_requests=1))
        except ResourceBudgetExceeded:
            return False
        reservation.settle(ResourceUsage(model_requests=1))
        return True

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(reserve_one, range(40)))

    assert sum(results) == 10
    assert budget.snapshot().usage.model_requests == 10
    assert budget.snapshot().reserved.model_requests == 0


@pytest.mark.parametrize(
    "usage",
    [
        ResourceUsage(model_requests=0),
        ResourceUsage(input_tokens=0),
        ResourceUsage(output_tokens=0),
        ResourceUsage(cost_usd=0),
    ],
)
def test_zero_usage_is_valid(usage: ResourceUsage) -> None:
    assert usage.model_requests == 0


@pytest.mark.parametrize("value", [-1, True, 1.5])
def test_policy_rejects_invalid_integer_limits(value: object) -> None:
    with pytest.raises(ValueError):
        ResourceBudgetPolicy(max_input_tokens=value)  # type: ignore[arg-type]


def test_policy_rejects_non_finite_or_negative_cost() -> None:
    for value in (-0.1, float("inf"), float("nan"), True):
        with pytest.raises(ValueError):
            ResourceBudgetPolicy(max_cost_usd=value)  # type: ignore[arg-type]



def test_unconfigured_budget_dimensions_are_reported_as_unbounded() -> None:
    budget = ResourceBudget(ResourceBudgetPolicy(max_model_requests=3))
    remaining = budget.snapshot().remaining
    assert remaining.model_requests == 3
    assert remaining.input_tokens is None
    assert remaining.output_tokens is None
    assert remaining.cost_usd is None
