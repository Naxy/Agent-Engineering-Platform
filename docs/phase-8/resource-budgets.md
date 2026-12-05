# Phase 8.6.1 · Resource Budget Foundation

## Goal

Provide a small provider-neutral budget primitive that multiple Agents in one
Python process can share. A caller reserves estimated resources before an
external model request, then settles the reservation with provider-reported
usage after the request completes.

## Budget dimensions

- Model request count
- Input tokens
- Output tokens
- Estimated or actual cost in USD

Each policy limit is optional. An omitted limit is unbounded.

## Lifecycle

1. Build a `ResourceBudgetPolicy` with the limits for one execution or tenant.
2. Share one `ResourceBudget` instance among the Agents participating in that
   execution.
3. Call `reserve(ResourceUsage(...))` before starting a model request.
4. Call `reservation.settle(actual_usage)` when usage is known.
5. Call `reservation.release()` when the request never starts or no usage is
   incurred.

Reservations are atomic and thread-safe within one process. They account for
both committed usage and outstanding reservations, preventing concurrent
callers from independently consuming the same remaining allowance.

## Important accounting semantics

Actual provider usage is authoritative. If actual usage exceeds the estimate,
the budget records the actual amount and marks the exceeded dimension. It does
not discard or clamp incurred usage. Further reservations that would exceed
the configured limit are rejected.

This means estimates are a preflight guard, not a guarantee against provider
overruns. Hard provider-side token caps, where supported, should also be set.

## Scope and limitations

- Process-local only; not shared between hosts or persisted across restarts.
- Prices use caller-supplied USD rates. Currency conversion is outside the budget.
- Does not yet interrupt an in-flight model request.
- Does not reserve tool execution, CPU, memory, or wall-clock time.

## Verification

Run:

```powershell
python -m pytest -q tests/test_resource_budget.py
python -m pytest -q
python -m ruff check .
```


## Phase 8.6.2 · AsyncAgent request enforcement

`AsyncAgent` accepts an optional shared `ResourceBudget`. When configured, it
atomically reserves one model-request unit immediately before each provider
call. If the request-count budget is exhausted, the provider is not invoked.

After a provider call returns, the request unit is settled as consumed. If the
provider raises or the coroutine is cancelled, the attempt is also counted
conservatively: the caller cannot reliably know whether the remote gateway
received or processed the request. Reservations are never left outstanding by
these paths.

Pass the same budget instance to multiple AsyncAgent instances to enforce one
process-local shared request cap. Existing behavior is unchanged when no budget
is configured.

The initial integration covered request counts. Token settlement extends it
in Phase 8.6.3. Independent worker processes require a shared atomic store.

## Phase 8.6.3 · Token settlement

AsyncAgent settles input and output tokens independently using reported counts
where available and the reserved estimate otherwise. The snapshot counts
unknown input and output measurements separately. See
[Provider Token Usage](provider-token-usage.md) for the reservation options,
provider compatibility, and failure behavior.

## Phase 8.6.4 · Cost settlement

With [model prices](model-pricing.md) configured, AsyncAgent reserves the
estimated token cost and settles priced usage in the same reservation as
input and output counts.

## Phase 8.6.5 · Governance

See [Budget Governance](budget-governance.md) for configurable threshold
warnings, bounded audit history, and lower-output fallback on admission denial.
