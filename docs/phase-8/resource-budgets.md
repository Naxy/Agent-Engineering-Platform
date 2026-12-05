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
- Does not yet extract token usage from provider responses.
- Does not calculate provider prices or exchange rates.
- Does not yet interrupt an in-flight model request.
- Does not reserve tool execution, CPU, memory, or wall-clock time.

These are intentional follow-up slices. Phase 8.6.2 will integrate shared
budgets with Agent request execution; subsequent work will normalize provider
usage and add price configuration.

## Verification

Run:

```powershell
python -m pytest -q tests/test_resource_budget.py
python -m pytest -q
python -m ruff check .
```
