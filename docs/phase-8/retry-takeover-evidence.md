# M8.3 — Conflict, Retry, Takeover & Correlated Evidence

## Host policy

`RoleRetryPolicy` is configured by the trusted host per registered role and bound into immutable task registration:
- `max_attempts`: finite integer 1–5.
- `retryable_categories`: explicit allow-list (`provider_unavailable`, `provider_timeout`, `rate_limited`, `resource_busy`).
- `base_delay_seconds` / `max_delay_seconds`: finite bounded exponential backoff, maximum 30 seconds.
- `replay_safe`: host declaration that rerunning an interrupted attempt cannot duplicate side effects.

The deterministic conflict policy rejects stale worker results, rejects duplicate commits and preserves an already committed task result. The model cannot change these rules.

## Durable attempt journal

Retry policy use requires `SQLiteTraceStore`. Before invoking a role, the executor writes a durable `multi_agent.role.attempt.start` span with execution/task/role/attempt/worker/fencing identity. On completion it must persist a finish span with outcome, failure category, duration and available model measurements. If the finish journal write fails, the role result is not committed; the task fails closed and the durable start record still consumes the attempt budget.

The attempt count is derived from durable start spans, not process memory. A crash after start consumes an attempt. A retry occurs only for an explicitly classified retryable failure and only while the role budget remains. Backoff is bounded and lease ownership is rechecked before and after waiting.

## Takeover and side-effect safety

The existing `TaskExecutionEngine` lease/fencing token remains the commit authority. A stale worker cannot commit after a newer lease is acquired. A conflict span records `decision=reject_stale_result`.

If a process disappears after starting a role but before a durable finish/commit:
- A `replay_safe=false` role is not re-executed automatically; the task fails closed and requires host reconciliation.
- A `replay_safe=true` role may be attempted again under a newer fencing token, if the persisted attempt budget permits.
- A previously successful role result that was not committed is treated as potentially side-effecting under the same replay rule.

This deliberately prefers a visible blocked task over duplicate file/network side effects. M8.3 does not assume all roles are idempotent.

## Correlated model evidence

Each model attempt records provider class, model identifier, usage status, input/output/total/cached/reasoning counts, USD cost when a configured `ModelPrice` and usable provider counts are available, whether the cost is estimated, and latency. Unknown values remain null. Trace evidence contains no prompts, API keys or raw provider error bodies.

`MultiAgentCoordinator.load_role_evidence` returns sanitized role-attempt and conflict spans for inspection only.

## Acceptance

- Retry categories are host-classified; non-retryable errors do not retry.
- Attempts and budgets survive process restart.
- A role result is not committed unless its finish evidence is durably recorded.
- Max attempts and backoff are finite and enforced.
- Non-replay-safe interrupted work is not re-executed; replay-safe takeover uses a newer fencing token.
- Stale results and duplicate commits cannot overwrite a committed task.
- Retry/conflict policy changes cannot resume an existing execution.
- Model usage/cost/latency is correlated to execution, task, role and attempt; unknown values remain unknown.
- Full Python quality and relevant host/browser acceptance pass on the exact final PR head.
