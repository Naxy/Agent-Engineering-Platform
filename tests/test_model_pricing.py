import asyncio
from decimal import Decimal

import pytest

from agent_engineering import (
    AsyncAgent,
    AsyncToolRegistry,
    Message,
    ModelCostLedger,
    ModelPrice,
    ResourceBudget,
    ResourceBudgetExceeded,
    ResourceBudgetPolicy,
    TokenUsage,
    ToolCall,
)


@pytest.mark.parametrize("invalid", ["bad", "-0.02", "Infinity", "NaN", True, 1.25])
def test_invalid_model_price(invalid):
    with pytest.raises(ValueError):
        ModelPrice(invalid, 1)


def test_model_price_discounts_cache_and_prices_reasoning_once():
    price = ModelPrice("2", "5", "0.5")
    cost = price.calculate(TokenUsage(500_000, 200_000, 700_000, 200_000, 50_000))
    assert cost.input_usd == Decimal("0.7")
    assert cost.output_usd == Decimal(1)
    assert cost.total_usd == Decimal("1.7")
    assert not cost.estimated
    assert price.calculate(TokenUsage(100_000, 0)).total_usd == Decimal("0.2")
    assert price.calculate(TokenUsage(100_000, 0)).estimated
    assert price.calculate(TokenUsage(100_000, 0, cached_input_tokens=0)).estimated is False
    with pytest.raises(ValueError, match="cached"):
        ModelPrice(1, 1, 2)


def test_missing_counts_apply_estimates_independently():
    price = ModelPrice(2, 5, "0.5")
    partial = TokenUsage(output_tokens=2_000, cached_input_tokens=100_000)
    cost = price.calculate(partial, input_estimate=3_000, output_estimate=3_000)
    assert cost.total_usd == Decimal("0.016")
    assert cost.estimated


def test_concurrent_runs_roll_up_by_run_agent_and_shared_ledger():
    async def run():
        class Provider:
            def __init__(self, model):
                self.model = model

            async def complete(self, messages, tools=()):
                await asyncio.sleep(0)
                return Message("assistant", "ok", usage=TokenUsage(10_000, 20_000))

        prices = {"a": ModelPrice(2, 4), "b": ModelPrice(1, 2)}
        ledger = ModelCostLedger()
        a, b = [
            AsyncAgent(
                provider=Provider(model), tools=AsyncToolRegistry(),
                model_prices=prices, cost_ledger=ledger,
            )
            for model in prices
        ]
        first, second, third = await asyncio.gather(
            a.run_with_result("one"), b.run_with_result("two"), a.run_with_result("three")
        )
        assert len({first.run_id, second.run_id, third.run_id}) == 3
        assert ledger.total_usd(run_id=first.run_id) == Decimal("0.1")
        assert ledger.records(run_id=second.run_id)[0].model == "b"
        assert ledger.total_usd(agent_id=a.agent_id) == Decimal("0.2")
        assert ledger.total_usd(agent_id=b.agent_id) == Decimal("0.05")
        assert ledger.total_usd() == Decimal("0.25")

    asyncio.run(run())


def test_multiple_turns_and_budget_use_settled_cost():
    class Provider:
        async def complete(self, messages, tools=()):
            assert budget.snapshot().reserved.cost_usd == 0.1
            if messages[-1].role == "user":
                return Message(
                    "assistant",
                    tool_calls=(ToolCall("id", "lookup", {}),),
                    usage=TokenUsage(5_000, 5_000),
                )
            return Message("assistant", "ok", usage=TokenUsage(5_000, 5_000))

    budget = ResourceBudget(ResourceBudgetPolicy(max_cost_usd=0.15))
    agent = AsyncAgent(
        provider=Provider(), tools=AsyncToolRegistry(), resource_budget=budget,
        model_prices={"legacy": ModelPrice(2, 2)}, pricing_model="legacy",
        input_token_estimate=20_000, output_token_estimate=30_000,
    )
    result = asyncio.run(agent.run_with_result("go"))
    assert result.output == "ok"
    records = agent.cost_ledger.records(run_id=result.run_id)
    assert [record.turn for record in records] == [1, 2]
    assert agent.cost_ledger.total_usd(run_id=result.run_id) == Decimal("0.04")
    assert budget.snapshot().usage.cost_usd == 0.04
    assert budget.snapshot().reserved.cost_usd == 0


@pytest.mark.parametrize("cancel", [False, True])
def test_pricing_reservation_and_cost_for_lost_response(cancel):
    async def run():
        started = asyncio.Event()

        class Provider:
            model = "a"

            async def complete(self, messages, tools=()):
                started.set()
                if cancel:
                    await asyncio.Future()
                raise OSError("response lost")

        budget = ResourceBudget(ResourceBudgetPolicy(max_cost_usd=0.01))
        agent = AsyncAgent(
            provider=Provider(), tools=AsyncToolRegistry(), resource_budget=budget,
            model_prices={"a": ModelPrice(1, 1)},
            input_token_estimate=5_000, output_token_estimate=5_000,
        )
        task = asyncio.create_task(agent.run("go"))
        await started.wait()
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else OSError):
            await task
        record, = agent.cost_ledger.records()
        assert record.cost.estimated
        assert record.cost.total_usd == Decimal("0.01")
        assert budget.snapshot().usage.cost_usd == 0.01
        assert budget.snapshot().reserved.cost_usd == 0
        with pytest.raises(ResourceBudgetExceeded, match="cost_usd"):
            await agent.run("blocked")
        assert len(agent.cost_ledger.records()) == 1

    asyncio.run(run())
