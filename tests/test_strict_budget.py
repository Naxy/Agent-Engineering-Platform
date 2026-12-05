import asyncio

import pytest

from agent_engineering import (
    AsyncAgent,
    AsyncToolRegistry,
    BudgetAdmissionRejected,
    Message,
    ModelPrice,
    ResourceBudget,
    ResourceBudgetExceeded,
    ResourceBudgetPolicy,
    TokenUsage,
)


class Provider:
    model = "test"

    def __init__(self, usage=None):
        self.usage = usage
        self.calls = 0

    async def complete(self, messages, tools=()):
        self.calls += 1
        return Message("assistant", "ok", usage=self.usage)


def build_agent(budget, provider, **settings):
    options = {
        "input_token_estimate": 3, "output_token_estimate": 5,
        "model_prices": {"test": ModelPrice(1, 1)},
        **settings,
    }
    return AsyncAgent(
        provider=provider, tools=AsyncToolRegistry(), resource_budget=budget, **options,
    )


@pytest.mark.parametrize(("settings", "reason"), [
    ({"input_token_estimate": None}, "token_estimate_unknown"),
    ({"output_token_estimate": 0}, "token_estimate_zero"),
    ({"model_prices": None}, "model_price_unknown"),
    ({"model_prices": {}}, "model_price_unknown"),
])
def test_strict_admission_audits_preflight_denials(settings, reason):
    budget = ResourceBudget(ResourceBudgetPolicy(strict=True))
    provider = Provider()
    agent = build_agent(budget, provider, **settings)
    with pytest.raises(BudgetAdmissionRejected, match=reason):
        asyncio.run(agent.run("hello"))
    assert provider.calls == 0
    event, = budget.audit_records()
    assert event.action == "reject" and event.reason == reason and event.context.turn == 1


@pytest.mark.parametrize(("usage", "input_used", "reason"), [
    (None, 3, "usage_missing"),
    (TokenUsage(input_tokens=2), 2, "usage_partial"),
])
def test_strict_budget_retains_estimate_and_blocks_after_unknown_usage(usage, input_used, reason):
    budget = ResourceBudget(ResourceBudgetPolicy(strict=True))
    provider = Provider(usage)
    agent = build_agent(budget, provider)
    assert asyncio.run(agent.run("one")) == "ok"
    assert budget.snapshot().usage.input_tokens == input_used
    assert budget.snapshot().usage.output_tokens == 5
    assert budget.audit_records()[-1].reason == reason
    with pytest.raises(BudgetAdmissionRejected, match="prior_usage_unconfirmed"):
        asyncio.run(agent.run("two"))
    assert provider.calls == 1


def test_compatible_budget_keeps_zero_estimates_and_missing_prices():
    budget = ResourceBudget(ResourceBudgetPolicy(max_model_requests=2))
    provider = Provider()
    agent = build_agent(
        budget, provider, input_token_estimate=0, output_token_estimate=0, model_prices=None,
    )
    assert asyncio.run(agent.run("one")) == "ok"
    assert asyncio.run(agent.run("two")) == "ok"
    assert budget.snapshot().unknown_input_requests == 2


def test_strict_concurrent_reservation_and_actual_overrun():
    async def scenario():
        entered = asyncio.Event()
        release = asyncio.Event()

        class Blocking(Provider):
            async def complete(self, messages, tools=()):
                entered.set()
                await release.wait()
                return await super().complete(messages, tools)

        budget = ResourceBudget(ResourceBudgetPolicy(strict=True, max_output_tokens=6))
        provider = Blocking(TokenUsage(input_tokens=3, output_tokens=7))
        agent = build_agent(budget, provider)
        first = asyncio.create_task(agent.run("one"))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            with pytest.raises(ResourceBudgetExceeded, match="output_tokens"):
                await agent.run("two")
        finally:
            release.set()
        assert await first == "ok"
        assert budget.snapshot().usage.output_tokens == 7
        assert budget.snapshot().exceeded == ("output_tokens",)
        with pytest.raises(ResourceBudgetExceeded, match="output_tokens"):
            await agent.run("three")
        assert provider.calls == 1
        events = budget.audit_records()
        assert any(event.action == "overrun" for event in events)
        assert [event.reason for event in events if event.action == "reject"] == [
            "insufficient_budget", "insufficient_budget",
        ]

    asyncio.run(scenario())
