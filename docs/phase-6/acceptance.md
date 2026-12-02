# Phase 6 · Durable Execution Observability — Acceptance Report

**Status:** Complete  
**Baseline commit:** `047838a2156df43a7358b9485d6d8e8ef189ff61`  
**Phase 6.5 merge commit:** `28b78b501f4bacc4dfe56a9dbf431b6aba66baba`

## Outcome

Phase 6 closes the observability gap in the durable async dispatch path while reusing the project's provider-neutral tracing, structured logging, metrics, and optional OpenTelemetry foundations. It does not add a telemetry backend, dashboard, alert manager, or distributed scheduler.

## Delivered slices

- **6.1 — Dispatcher lifecycle events:** metadata-only dispatch lifecycle events; callback failures are isolated from execution.
- **6.2 — Queue metrics and bounded inspection:** queue state aggregates, oldest pending/claimed age, low-cardinality metrics, and transactional SQLite counters.
- **6.3 — OpenTelemetry correlation:** a dispatch-attempt span correlated with the existing Agent/model/tool span hierarchy; no synthetic parentage or high-cardinality metric labels.
- **6.4 — CLI operational inspection:** queue summary, per-run sanitized error type, and bounded dead-letter inspection; raw error text and task payloads are not emitted.
- **6.5 — Fault-injection acceptance:** deterministic tests for metrics recorder failures, simultaneous event/metrics failures during queue lease loss, run-lease-loss retry behavior, and OpenTelemetry span-event recording failures.

## Local acceptance evidence

- Full test suite: **374 passed in 11.76s**.
- Ruff: **All checks passed**.
- Phase 6.5 focused tests: **14 passed in 2.76s**.
- Phase 6.4 CLI smoke checks: queue summary, per-run status, and bounded dead-letter listing completed locally. The inspected run was completed with checkpoint version 5 and no recorded error type.

GitHub Actions was unavailable under the current repository/account usage restriction. The above are local verification results; they are not represented as a successful Actions run.

## Safety invariants verified

1. Queue state, queue lease token, worker lease, fencing token, checkpoint, and execution ledger remain the correctness and recovery sources of truth.
2. Event callbacks, metrics recorders, and OpenTelemetry span recording are best-effort telemetry only; they are not durable audit records.
3. Telemetry failures do not grant an expired queue claim or stale worker permission to write a checkpoint or finalize a task.
4. Unknown external tool outcomes remain dead-letter/manual-reconciliation cases; no automatic replay is inferred to be safe.
5. Shutdown remains drain-only and does not forcibly cancel provider/tool work.
6. Routine observability output remains metadata-only and excludes prompt bodies, tool arguments/results, credentials, and raw exception text.

## Operational boundaries

- The durable queue and leases use SQLite and remain single-host/multi-process, not multi-host distributed scheduling.
- Telemetry export success is not implied by successful task execution.
- Queue lease loss may leave a task claimed until lease expiry and reclaim by a valid owner.
- A checkpoint may remain RUNNING after lease loss; a later valid owner reconciles from durable checkpoint and execution ledger.
- External side effects remain at-least-once/unknown-outcome boundaries and require idempotency or manual reconciliation.

## Follow-up outside Phase 6

Phase 5 still has two manual acceptance items: confirm the state after graceful worker shutdown, and perform a carefully controlled abrupt-process-loss/reclaim exercise. These are intentionally not claimed as completed by Phase 6 acceptance.
