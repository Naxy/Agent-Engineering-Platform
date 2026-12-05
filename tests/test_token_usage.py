import asyncio

import pytest

from agent_engineering import (
    AsyncAgent,
    AsyncToolRegistry,
    Message,
    ResourceBudget,
    ResourceBudgetExceeded,
    ResourceBudgetPolicy,
    TokenUsage,
)
from agent_engineering.token_usage import normalize_openai_usage


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, TokenUsage()),
        ({}, TokenUsage()),
        ([], TokenUsage(invalid_fields=("usage",))),
        ({"total_tokens": 6}, TokenUsage(total_tokens=6)),
        ({"input_tokens": 0, "output_tokens": 0}, TokenUsage(0, 0)),
        (
            {"input_tokens": True, "output_tokens": -1, "total_tokens": "5"},
            TokenUsage(invalid_fields=("input_tokens", "output_tokens", "total_tokens")),
        ),
        (
            {
                "input_tokens": 4, "output_tokens": 5, "total_tokens": 12,
                "input_tokens_details": {"cached_tokens": 5},
                "output_tokens_details": {"reasoning_tokens": 2},
            },
            TokenUsage(
                4, 5, reasoning_tokens=2, invalid_fields=("total_tokens", "cached_input_tokens")
            ),
        ),
    ],
)
def test_normalize_usage(raw, expected):
    assert normalize_openai_usage(raw) == expected


def test_usage_status_distinguishes_real_zero_and_unknown():
    assert TokenUsage().status == "missing"
    assert not TokenUsage().usage_available
    assert TokenUsage(output_tokens=0).status == "partial"
    assert TokenUsage(0, 0).status == "known"
    assert TokenUsage(0, 0).usage_available
    assert normalize_openai_usage({"input_tokens": 1.0}).status == "invalid"


@pytest.mark.parametrize(
    ("usage", "input_used", "output_used", "unknown_input", "unknown_output"),
    [
        (TokenUsage(4, 0), 4, 0, 0, 0),
        (TokenUsage(output_tokens=2), 5, 2, 1, 0),
        (None, 5, 6, 1, 1),
        (normalize_openai_usage({"input_tokens": 2, "output_tokens": False}), 2, 6, 0, 1),
    ],
)
def test_async_agent_settles_reported_counts_and_estimates(
    usage, input_used, output_used, unknown_input, unknown_output
):
    class Provider:
        async def complete(self, messages, tools=()):
            assert budget.snapshot().reserved.input_tokens == 5
            return Message("assistant", "ok", usage=usage)

    budget = ResourceBudget(ResourceBudgetPolicy())
    agent = AsyncAgent(
        provider=Provider(), tools=AsyncToolRegistry(), resource_budget=budget,
        input_token_estimate=5, output_token_estimate=6,
    )
    assert asyncio.run(agent.run("go")) == "ok"
    snapshot = budget.snapshot()
    assert snapshot.usage.input_tokens == input_used
    assert snapshot.usage.output_tokens == output_used
    assert snapshot.unknown_input_requests == unknown_input
    assert snapshot.unknown_output_requests == unknown_output
    assert snapshot.reserved.model_requests == 0
    assert snapshot.reserved.input_tokens == snapshot.reserved.output_tokens == 0


def test_async_agent_atomic_reservation_and_actual_overrun():
    async def run():
        started = asyncio.Event()
        unblock = asyncio.Event()

        class Provider:
            async def complete(self, messages, tools=()):
                started.set()
                await unblock.wait()
                return Message("assistant", "ok", usage=TokenUsage(7, 2))

        budget = ResourceBudget(ResourceBudgetPolicy(max_input_tokens=5))
        first, second = [
            AsyncAgent(
                provider=Provider(), tools=AsyncToolRegistry(), resource_budget=budget,
                input_token_estimate=3,
            )
            for _ in range(2)
        ]
        task = asyncio.create_task(first.run("go"))
        await started.wait()
        with pytest.raises(ResourceBudgetExceeded, match="input_tokens"):
            await second.run("busy")
        unblock.set()
        assert await task == "ok"
        snapshot = budget.snapshot()
        assert snapshot.usage.input_tokens == 7
        assert snapshot.exceeded == ("input_tokens",)
        assert snapshot.reserved.input_tokens == 0
        with pytest.raises(ResourceBudgetExceeded, match="input_tokens"):
            await second.run("overrun")

    asyncio.run(run())


@pytest.mark.parametrize("cancel", [False, True])
def test_failed_attempt_keeps_token_estimates(cancel):
    async def run():
        started = asyncio.Event()

        class Provider:
            async def complete(self, messages, tools=()):
                started.set()
                if cancel:
                    await asyncio.Future()
                raise OSError("response lost")

        budget = ResourceBudget(ResourceBudgetPolicy())
        agent = AsyncAgent(
            provider=Provider(), tools=AsyncToolRegistry(), resource_budget=budget,
            input_token_estimate=3, output_token_estimate=4,
        )
        task = asyncio.create_task(agent.run("go"))
        await started.wait()
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else OSError):
            await task
        snapshot = budget.snapshot()
        assert snapshot.usage.model_requests == 1
        assert snapshot.usage.input_tokens == 3
        assert snapshot.usage.output_tokens == 4
        assert snapshot.unknown_input_requests == snapshot.unknown_output_requests == 1
        assert snapshot.reserved.model_requests == 0

    asyncio.run(run())
