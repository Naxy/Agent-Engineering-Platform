# ADR-0010: Leased Task Execution

- Status: Proposed
- Date: 2026-11-28
- Scope: Phase 2 · Task Execution V1.1

## Context

Task Planning V1 persists a validated dependency DAG but deliberately does not
execute tasks. The platform already has a durable Agent Run queue and Worker
leases. Reusing that queue for plan tasks would couple two different work
identities: an Agent Run is resumable conversation execution, while a Plan Task
is a dependency-governed unit of application work with its own result.

## Decision

Introduce a separate, provider-independent Task Execution Engine.

1. Applications inject a `TaskExecutor` implementation. The engine does not
   execute task descriptions as code and does not infer tool permissions.
2. `TaskLeaseStore` provides atomic per-(plan_id, task_id) acquire, renew,
   ownership validation, and release operations.
3. In-memory and SQLite implementations are provided. SQLite targets one host
   with multiple processes; it is not a multi-host distributed lease service.
4. The engine claims only dependency-ready tasks. Independent tasks may be
   claimed by separate workers concurrently.
5. A claim persists RUNNING state with optimistic plan version checks. The
   executor returns a non-empty result to complete a task; exceptions mark it
   FAILED. Failed tasks are terminal in this release.
6. An expired RUNNING task can be reclaimed. The new owner receives a larger
   fencing token; the old claim is rejected by lease validation.
7. The idempotency key is stable per plan/task and is passed with the fencing
   token to the executor.
8. The caller renews long-running claims. The engine does not create background
   heartbeat threads.

## Consistency and failure semantics

Plan state and lease state are stored behind separate interfaces. Even when
both SQLite stores use the same database file, this version does not guarantee
an atomic transaction across lease ownership and plan mutation. The engine
validates ownership immediately before result persistence, but a narrow
check-then-write race remains.

This design is at-least-once under worker crashes: an expired task may execute
again. External effects must use the supplied stable idempotency key or provide
reconciliation. Downstream systems that support fencing should reject requests
with stale fencing tokens. The engine does not claim exactly-once effects.

## Consequences

Positive:
- Keeps Agent Run scheduling separate from Plan Task scheduling.
- Supports multiple workers and parallel independent tasks.
- Makes lease ownership and recovery explicit and testable.
- Keeps task execution independent of LLM providers and Agent internals.

Trade-offs:
- Requires applications to implement and authorize executors.
- Requires callers to renew long-running claims.
- SQLite remains single-host coordination.
- No retry policy, backoff, DLQ, cancellation, compensation, or cross-store
  transaction is included.

## Security

Task plans and executor results are untrusted application data. A plan is not
an authorization grant. Executors must enforce tool allowlists, parameter-level
authorization, approvals, timeouts, and idempotency. Do not execute model
generated descriptions directly as shell commands, SQL, or code.
