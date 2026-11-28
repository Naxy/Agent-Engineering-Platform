# ADR-0009: Task Planning V1

- Status: Accepted
- Date: 2026-11-28

## Context

The Agent runtime can execute tool calls and persist run state, while Context Management preserves bounded conversation history. The next capability is goal decomposition and explicit task lifecycle management. Planning must not be coupled to a particular model provider or be confused with authorization or execution.

## Decision

1. Define immutable `Task` and `TaskPlan` models independent of provider SDKs.
2. Represent dependencies as a directed acyclic graph. Validate unique IDs, known references, self-dependencies, and cycles at plan construction.
3. Derive ready and blocked task sets from task states and dependency relationships.
4. Enforce transitions: PENDING → RUNNING → COMPLETED or FAILED. A task can start only after all dependencies complete.
5. Define `TaskPlanner` and provide `ProviderTaskPlanner` over the existing `LLMProvider`.
6. Treat the goal as untrusted JSON user data; expose no tools to the planning request; accept only strict JSON task definitions. Ignore model-supplied execution state by rejecting unknown fields and initializing every task as PENDING.
7. Persist plans through `TaskPlanStore`, with in-memory and SQLite implementations using optimistic version checks.
8. Keep task-plan persistence separate from AgentRunState for V1. The application correlates plan and run IDs.

## Consequences

### Positive

- Task decomposition is testable without a live model.
- Dependency order and state transitions are deterministic and validated.
- Provider-generated plans cannot mark work complete or execute tools.
- SQLite persistence supports restart recovery and stale-write detection.
- The model layer can later support alternative planners and execution engines.

### Trade-offs and limitations

- V1 validates structural correctness, not semantic usefulness or completeness of a plan.
- V1 does not execute tasks, dispatch workers, or coordinate concurrent task execution.
- Failed tasks are terminal; retries, replanning, cancellation, and compensation are future work.
- SQLite is single-host only.
- Plan and Agent checkpoint stores do not share an atomic transaction.
- Prompt-injection defenses do not make provider output trusted; executors must independently enforce authorization.
