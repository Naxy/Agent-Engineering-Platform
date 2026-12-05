# Phase 8.6.5 · Budget Governance

Share a `ResourceBudget` among AsyncAgent instances in the same process.
The budget checks committed usage and outstanding reservations together,
rejects requests that cannot fit, and records provider overruns at settlement.
The same check runs before every model turn. Positive input and output
estimates protect their respective dimensions before dispatch. Provider and
input variability can still cause overrun, which is charged at actual usage.

Configure `warning_fraction` between zero (exclusive) and one (inclusive)
to expose dimensions at or above that fraction in
`budget.snapshot().warning_dimensions`. The threshold includes in-flight
reservations. Settlement can return a dimension below its warning line when
the reserved amount exceeds its actual usage.

```python
policy = ResourceBudgetPolicy(
    max_model_requests=25,
    max_input_tokens=60_000,
    max_output_tokens=16_000,
    max_cost_usd=0.50,
    warning_fraction=0.8,
    audit_capacity=256,
)
budget = ResourceBudget(policy)
```

For auditing, `audit_capacity` sets the size of an in-memory ring buffer.
A zero capacity disables retention. `budget.audit_records(after_sequence=...)`
returns retained events for reservation, rejection, settlement, release,
warning crossings, and overruns. Sequence numbers support polling and
detection of eviction. Agent events carry the run ID, turn, and whether
the reservation was a fallback. Generic budget callers can omit this context.

## Lower-output fallback

Set `fallback_output_token_limit` to a positive value below
`output_token_estimate`. A provider implementing `OutputLimitedAsyncProvider`
receives the admitted output limit for either profile. On rejection for
output tokens or USD cost, AsyncAgent tries one lower-output reservation.
It then sends at most one provider request. Rejection for another dimension
propagates immediately. The fallback retains the original input estimate and
recalculates estimated cost with the lower output limit.

The native async Responses client sends `max_output_tokens`. OpenAI's
Responses endpoint requires at least 16. The native async Chat Completions
client sends `max_completion_tokens`. Compatible gateways must support this
field to use the fallback. If a capped response reports truncation, the
provider raises an incomplete-response error and AsyncAgent settles any
reported usage. [Responses API reference](https://developers.openai.com/api/reference/python/resources/responses/methods/create) · [Chat Completions API reference](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)

The budget, warning state, and audit buffer are process-local. Independent
workers need a shared atomic budget store and a durable audit sink.
