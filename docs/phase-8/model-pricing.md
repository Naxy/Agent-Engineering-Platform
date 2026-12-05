# Phase 8.6.4 · Model Pricing and Cost Accounting

Supply a mapping from model identifiers to `ModelPrice` values. Rates are
USD per million tokens. Use decimal strings, integer rates, or `Decimal`
values. Each entry contains input and output rates with an optional cached
input rate. Reasoning tokens are included in the output rate.

```python
from agent_engineering import AsyncAgent, ModelCostLedger, ModelPrice

prices = {"example-model": ModelPrice("2", "5", "0.5")}
ledger = ModelCostLedger()
agent = AsyncAgent(
    provider=provider,
    tools=tools,
    model_prices=prices,
    cost_ledger=ledger,
    input_token_estimate=4_000,
    output_token_estimate=1_000,
)
result = await agent.run_with_result("Summarize this task.")
run_cost = ledger.total_usd(run_id=result.run_id)
agent_cost = ledger.total_usd(agent_id=agent.agent_id)
shared_cost = ledger.total_usd()
```

By default the pricing key comes from the provider's `model`. Set
`pricing_model` to select an explicit key for legacy providers or gateways
that need disambiguation. A priced agent rejects an unmapped model before
dispatch. Use a consistent pricing key for routed models.

Before a call, the budget estimate prices all reserved input at the full rate.
Settlement uses reported counts when available. A reported cache discount
applies only to a known input count. Missing measurements retain the
corresponding estimate or full input rate and mark the amount as estimated.
Failed attempts and cancellations can still incur cost, so their estimates
are recorded too. Records are appended for actual attempts, including retries.

The ledger stores Decimal amounts per request along with the agent, run,
model, and turn. Share one ledger among participating agents to aggregate
their costs. Agents with pricing and no shared ledger create their own.
The ledger is in memory. A resumed run is included in earlier totals if the
same ledger remains available. ResourceBudget continues to expose USD as
numeric floats for compatibility.
