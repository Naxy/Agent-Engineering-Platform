import asyncio
from decimal import Decimal

import pytest

from agent_engineering import (
    AsyncAgent,
    AsyncToolRegistry,
    BudgetRequestContext,
    Message,
    ModelPrice,
    ResourceBudget,
    ResourceBudgetExceeded,
    ResourceBudgetPolicy,
    ResourceUsage,
    TokenUsage,
)
from agent_engineering.provider import ProviderError


@pytest.mark.parametrize("threshold", [0, -0.1, 1.1, True, float("inf")])
def test_warning_fraction_must_be_valid(threshold):
    with pytest.raises(ValueError, match="warning_fraction"):
        ResourceBudgetPolicy(warning_fraction=threshold)


def test_warning_rejection_release_and_overrun_audit():
    budget = ResourceBudget(ResourceBudgetPolicy(
        max_output_tokens=10, warning_fraction=0.8, audit_capacity=20,
    ))
    context = BudgetRequestContext("run", 1)
    reservation = budget.reserve(ResourceUsage(output_tokens=8), context=context)
    assert budget.snapshot().warning_dimensions == ("output_tokens",)
    with pytest.raises(ResourceBudgetExceeded, match="output_tokens"):
        budget.reserve(ResourceUsage(output_tokens=3))
    reservation.release()
    assert budget.snapshot().warning_dimensions == ()

    second = budget.reserve(ResourceUsage(output_tokens=2), context=context)
    snapshot = second.settle(ResourceUsage(output_tokens=11))
    assert snapshot.exceeded == ("output_tokens",)
    assert snapshot.warning_dimensions == ("output_tokens",)
    events = budget.audit_records()
    assert [event.action for event in events] == [
        "reserve", "warning", "reject", "release", "reserve", "settle", "overrun", "warning",
    ]
    assert events[1].context == context
    assert events[2].dimensions == ("output_tokens",)
    assert events[6].usage.output_tokens == 11
    assert budget.audit_records(after_sequence=events[-2].sequence) == events[-1:]


def test_bounded_audit_retains_sequence_after_eviction():
    budget = ResourceBudget(ResourceBudgetPolicy(audit_capacity=2))
    for _ in range(2):
        budget.reserve(ResourceUsage(model_requests=1)).settle(ResourceUsage(model_requests=1))
    assert [event.sequence for event in budget.audit_records()] == [3, 4]


class LimitedProvider:
    model = "model"

    def __init__(self, usage=None):
        self.limits = []
        self.usage = usage

    async def complete(self, messages, tools=()):
        pytest.fail("the output-limited path must apply to both attempts")

    async def complete_with_output_limit(self, messages, tools, *, max_output_tokens):
        self.limits.append(max_output_tokens)
        return Message("assistant", "ok", usage=self.usage)


@pytest.mark.parametrize(
    ("policy", "expected_limit"),
    [
        (ResourceBudgetPolicy(max_output_tokens=200, audit_capacity=20), 80),
        (ResourceBudgetPolicy(max_output_tokens=40, audit_capacity=20), 30),
        (ResourceBudgetPolicy(max_cost_usd=0.04, audit_capacity=20), 30),
    ],
)
def test_budget_fallback_sends_one_request_at_the_admitted_limit(policy, expected_limit):
    budget = ResourceBudget(policy)
    provider = LimitedProvider(usage=TokenUsage(input_tokens=0))
    agent = AsyncAgent(
        provider=provider, tools=AsyncToolRegistry(), resource_budget=budget,
        output_token_estimate=80, fallback_output_token_limit=30,
        model_prices={"model": ModelPrice(0, 1000)},
    )
    result = asyncio.run(agent.run_with_result("go"))
    assert result.output == "ok"
    assert provider.limits == [expected_limit]
    assert budget.snapshot().usage.output_tokens == expected_limit
    assert budget.snapshot().unknown_output_requests == 1
    assert agent.cost_ledger.total_usd() == Decimal(expected_limit) / 1_000
    events = budget.audit_records()
    assert events[-2].action == "reserve"
    assert events[-2].context == BudgetRequestContext(
        result.run_id, 1, fallback=expected_limit == 30,
    )
    assert events[-1].usage.model_requests == 1


@pytest.mark.parametrize(
    ("policy", "expected_rejections"),
    [
        (ResourceBudgetPolicy(max_model_requests=0, audit_capacity=20), 1),
        (ResourceBudgetPolicy(max_output_tokens=20, audit_capacity=20), 2),
    ],
)
def test_no_dispatch_if_the_budget_cannot_fit_either_limit(policy, expected_rejections):
    provider = LimitedProvider()
    budget = ResourceBudget(policy)
    agent = AsyncAgent(
        provider=provider, tools=AsyncToolRegistry(), resource_budget=budget,
        output_token_estimate=80, fallback_output_token_limit=30,
    )
    with pytest.raises(ResourceBudgetExceeded):
        asyncio.run(agent.run("go"))
    assert provider.limits == []
    assert budget.snapshot().reserved == ResourceUsage()
    assert [event.action for event in budget.audit_records()] == ["reject"] * expected_rejections


def test_concurrent_fallback_reserves_remaining_capacity_atomically():
    async def run():
        started = asyncio.Event()
        finish = asyncio.Event()

        class BlockingProvider(LimitedProvider):
            async def complete_with_output_limit(self, messages, tools, *, max_output_tokens):
                started.set()
                await finish.wait()
                return Message("assistant", "ok", usage=TokenUsage(2, max_output_tokens))

        budget = ResourceBudget(ResourceBudgetPolicy(
            max_output_tokens=90, warning_fraction=0.8, audit_capacity=20,
        ))
        provider = BlockingProvider()
        agent = AsyncAgent(
            provider=provider, tools=AsyncToolRegistry(), resource_budget=budget,
            output_token_estimate=80, fallback_output_token_limit=30,
        )
        running = asyncio.create_task(agent.run("first"))
        await started.wait()
        assert budget.snapshot().warning_dimensions == ("output_tokens",)
        with pytest.raises(ResourceBudgetExceeded):
            await agent.run("second")
        finish.set()
        assert await running == "ok"
        assert budget.snapshot().usage.output_tokens == 80
        assert budget.snapshot().reserved == ResourceUsage()

    asyncio.run(run())


def test_fallback_config_rejects_legacy_provider():
    with pytest.raises(TypeError, match="OutputLimitedAsyncProvider"):
        AsyncAgent(
            provider=object(), tools=AsyncToolRegistry(),
            resource_budget=ResourceBudget(ResourceBudgetPolicy()),
            output_token_estimate=20, fallback_output_token_limit=10,
        )


def test_incomplete_response_still_settles_reported_usage():
    class TruncatedProvider(LimitedProvider):
        async def complete_with_output_limit(self, messages, tools, *, max_output_tokens):
            raise ProviderError("incomplete", usage=TokenUsage(4, max_output_tokens))

    budget = ResourceBudget(ResourceBudgetPolicy(max_output_tokens=40))
    agent = AsyncAgent(
        provider=TruncatedProvider(), tools=AsyncToolRegistry(), resource_budget=budget,
        input_token_estimate=10, output_token_estimate=80, fallback_output_token_limit=30,
    )
    with pytest.raises(ProviderError, match="incomplete"):
        asyncio.run(agent.run("go"))
    snapshot = budget.snapshot()
    assert snapshot.usage == ResourceUsage(1, 4, 30)
    assert snapshot.reserved == ResourceUsage()
    assert snapshot.unknown_input_requests == snapshot.unknown_output_requests == 0
