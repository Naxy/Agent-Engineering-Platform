# Task Planning · V1

## Goal

Convert a user goal into a validated, dependency-aware task graph, then track task state durably. Planning is provider-independent at the contract and model level; the included `ProviderTaskPlanner` adapts the existing `LLMProvider`.

## Scope

V1 provides:

1. A normalized `Task` model with ID, title, description, dependencies, acceptance criteria, status, result, and error.
2. An immutable `TaskPlan` with graph validation, deterministic ready-task selection, and dependency-aware blocked-task detection.
3. Strict state transitions: pending → running → completed / failed.
4. Dependency validation: unique IDs, known references, no self-dependencies, and no cycles.
5. A `TaskPlanner` protocol and `ProviderTaskPlanner` implementation.
6. Strict JSON parsing; provider-supplied statuses, results, tool calls, extra fields, malformed dependencies, and oversized plans are rejected.
7. In-memory and SQLite plan stores with optimistic version checks.
8. Serialization and recovery of plan/task state across process restarts.

## Quick start

~~~python
from agent_engineering.provider import OpenAICompatibleChatClient
from agent_engineering.task_planning import (
    ProviderTaskPlanner,
    SQLiteTaskPlanStore,
)

planner = ProviderTaskPlanner(OpenAICompatibleChatClient(), max_tasks=20)
plan = planner.create_plan("Build a small order reconciliation API")

store = SQLiteTaskPlanStore("agent-runtime.db")
plan = store.save(plan)

# Start only tasks whose dependencies have completed.
for task in plan.ready_tasks:
    print(task.task_id, task.title)

# Persist each state transition with optimistic concurrency.
plan = plan.start_task("design-api")
plan = store.save(plan, expected_version=plan.version)
~~~

In application code, retain the version returned by each `save`. Build the next immutable plan from that saved version, then save with `expected_version` to reject stale concurrent updates.

## Planning contract

The provider receives the goal as JSON user data. Its system prompt says the goal is untrusted input and must not override the planner role or trigger execution. The planning request exposes no tools. The model must return one JSON object containing a non-empty `tasks` array. Each task has `id`, `title`, `description`, optional `dependencies`, and optional `acceptance_criteria`.

The planner does not trust model-generated execution state: all tasks start as PENDING, and only application transitions can mark work RUNNING, COMPLETED, or FAILED. Every dependency must refer to another task in the same plan, and the graph must be acyclic.

## Scheduling semantics

- `ready_tasks`: pending tasks whose direct dependencies are all COMPLETED, returned in plan declaration order.
- `blocked_tasks`: pending tasks with a failed dependency anywhere in their ancestor chain.
- A task can start only when it is pending and ready.
- A task can complete or fail only when it is running.
- A completed task must have a non-empty result; a failed task must have a non-empty error.
- The plan is completed only when every task is completed.
- Failed tasks are terminal in V1; automatic retries, replanning, cancellation, and manual override are not included.

Independent ready tasks can be scheduled concurrently by a future executor. V1 only exposes the validated ready set; it does not launch tasks or tools itself.

## Persistence and concurrency

`TaskPlanStore` defines save/load. `InMemoryTaskPlanStore` is for tests and single-process experiments. `SQLiteTaskPlanStore` persists plans as JSON and uses a transaction plus optimistic version checks to reject stale writes. SQLite supports single-host, multi-process coordination only; it is not a multi-host distributed plan store.

Plan persistence is separate from AgentRunState in V1. The application is responsible for correlating a plan ID with an Agent run ID and for deciding whether plan state and runtime checkpoints need a shared transaction boundary.

## Safety and reliability boundaries

- Planning never executes the goal and never receives tool schemas.
- Provider output is untrusted. Strict schema and graph validation run before a plan is returned.
- Prompt-injection wording is defense in depth, not a security boundary.
- A valid task plan is not an authorization grant. Every future executor must independently enforce tool allowlists, parameter-level authorization, approvals, timeouts, and idempotency.
- Provider errors propagate. V1 does not silently invent a fallback plan.
- The plan store persists task descriptions, results, and errors. Apply encryption, access control, retention, and deletion policies before storing sensitive business data.

## Not included

- Automatic task execution, worker dispatch, and parallel execution.
- Human approval workflows and task-level authorization policy.
- Retry/replan loops or compensation/saga behavior.
- AgentRunState integration or atomic transactions spanning runtime and plan stores.
- Semantic plan-quality scoring and model-as-judge evaluation.

## Acceptance criteria

- Invalid JSON and invalid dependency graphs are rejected before execution.
- Task transitions enforce dependency order.
- Ready tasks are deterministic; failed ancestors surface blocked descendants.
- Concurrent stale writes are rejected by both stores.
- SQLite state survives store recreation.
- Planning calls expose no tools and reject provider tool-call responses.


## Task Execution · V1.1

Task Execution adds a provider-independent execution layer on top of a persisted
TaskPlan. The application injects a `TaskExecutor`; the engine does not interpret
task descriptions as executable code and does not grant tools or permissions.

~~~python
from agent_engineering.task_execution import (
    InMemoryTaskLeaseStore,
    TaskExecutionEngine,
)
from agent_engineering.task_planning import InMemoryTaskPlanStore

class ExampleExecutor:
    def execute(self, task, context):
        # Replace with application-owned, authorized business logic.
        return f"Finished {task.title}"

plans = InMemoryTaskPlanStore()
plans.save(plan)
engine = TaskExecutionEngine(
    plans, InMemoryTaskLeaseStore(), ExampleExecutor(), lease_seconds=60
)

claim = engine.claim_next(plan.plan_id, owner_id="worker-1")
if claim is not None:
    result = engine.execute_claim(claim)
    print(result.task.status, result.task.result)
~~~

### Execution contract

- `claim_next` selects a ready PENDING task, atomically acquires its lease,
  then persists RUNNING using the plan store's optimistic version check.
- Independent ready tasks can be claimed by different engine instances. A task
  has at most one unexpired lease at a time.
- `execute_claim` invokes the injected executor and persists COMPLETED or FAILED.
  Executor exceptions are converted to a task error; they are not silently retried.
- `renew` returns a new `TaskClaim` carrying the renewed lease. Callers may
  still renew manually when using explicit clock values or disabling automatic
  heartbeat.
- In normal execution (`execute_claim(claim)` without an explicit `now`),
  the engine starts a background heartbeat. By default it renews every
  one-third of the lease duration; `heartbeat_interval` can override this
  with a finite positive interval shorter than `lease_seconds`.
- The heartbeat runs independently of the synchronous executor. It stops and
  joins before result persistence, and the engine validates the latest lease
  snapshot before committing the result. If renewal fails or ownership is
  lost, `execute_claim` raises `TaskLeaseLost` and does not persist a result.
- Passing an explicit `now` disables automatic heartbeat to preserve
  deterministic/manual-clock behavior. Set `automatic_heartbeat=False` to
  disable it explicitly.
- If a worker disappears, another worker can take over an expired RUNNING task.
  The task is reset to PENDING and started under a higher fencing token.
- The idempotency key is stable for a given `plan_id/task_id`, across attempts.
  Executors must use it when calling external systems.

### Reliability boundaries

The lease store uses atomic conditional writes and monotonically increasing
fencing tokens. The engine checks lease ownership before committing a result.
However, the Plan Store and Lease Store are separate contracts and do not share
an atomic transaction. A narrow race remains between ownership validation and
plan persistence; the fencing token is supplied to the executor so cooperating
downstream systems can reject stale owners. This is not exactly-once execution.
External side effects must be idempotent or reconcilable.

SQLite lease coordination is single-host / multi-process, not multi-host
distributed coordination. The engine does not provide automatic retry,
backoff, DLQ, cancellation, compensation, heartbeat threads, or Agent Run
checkpoint integration. Automatic heartbeat preserves a lease while a
synchronous executor is running, but it cannot safely terminate a blocked or
unresponsive Python function. A lost lease prevents the engine from committing
the returning worker's result; it does not undo external side effects already
performed. External actions still require stable idempotency and independent
authorization. The separate Plan Store / Lease Store transaction boundary and
its narrow check-then-write race remain unchanged.


## Task Execution · V1.3 Transactional Store

**SQLiteTaskExecutionStore** combines plan persistence and lease coordination
behind one SQLite database. Pass the same store instance as both the engine's
plan store and lease store to enable transactional execution:

~~~python
from agent_engineering.task_execution import TaskExecutionEngine
from agent_engineering.task_execution_store import SQLiteTaskExecutionStore

store = SQLiteTaskExecutionStore("agent-runtime.db")
store.save(plan)
engine = TaskExecutionEngine(
    store,
    store,
    ExampleExecutor(),
    lease_seconds=60,
)

claim = engine.claim_next(plan.plan_id, owner_id="worker-1")
if claim is not None:
    result = engine.execute_claim(claim)
~~~

In this mode:

- Claiming a task, acquiring its lease, and transitioning it to RUNNING happen
  in one SQLite transaction.
- Finalization verifies the exact owner, fencing token, lease snapshot, and
  expiry, then persists COMPLETED / FAILED and deletes the lease in one
  transaction.
- A stale worker cannot commit a task result after a newer fencing token has
  taken ownership.
- Plan version increments and task state changes are committed together with
  the lease transition.

The existing separate TaskPlanStore + TaskLeaseStore combination remains
supported for compatibility, but it retains the documented check-then-write
race. Use the unified store when atomic claim/finalization is required. The
unified store is still SQLite single-host / multi-process coordination, not a
multi-host distributed database.

### Crash and delivery semantics

The transaction makes the platform's task state and lease finalization atomic;
it cannot make an external side effect and a local SQLite commit one atomic
operation. If a worker performs an external action and crashes before
finalization commits, the task remains RUNNING until lease expiry and may be
executed again after takeover. This is at-least-once delivery, not exactly-once.
Executors must use the stable plan_id:task_id idempotency key with downstream
systems, or provide a reconciliation operation for ambiguous outcomes. A
fencing token only protects downstream systems that explicitly validate it.

A crash before the external action is attempted is also recovered by lease
expiry and takeover. A crash during the action has an unknown outcome; the
platform deliberately does not guess whether the action succeeded.
