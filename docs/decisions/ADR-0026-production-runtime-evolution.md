# ADR-0026: Production Runtime Evolution

- Status: Proposed
- Date: 2026-11-29
- Scope: Phase 4 · Agent Production Runtime

## Context

The platform already has a synchronous Agent loop, checkpoint persistence, a tool execution ledger, a persistent run queue, worker leases with fencing tokens, task planning/execution, and observability adapters. These are valuable runtime building blocks, but they do not yet constitute a production runtime with explicit admission, bounded concurrency, cooperative cancellation, deadlines, and controlled shutdown.

Current constraints:
- The LLM provider contract is synchronous.
- Function tools are synchronous callables executed in the Agent process.
- Python threads cannot be safely force-killed. Cancelling an await on a thread-backed call does not stop the underlying function.
- Checkpoints are written at safe Agent-loop boundaries; they do not make an in-flight provider request or external tool side effect transactional.
- SQLite queue and lease implementations are local/single-host, not multi-host distributed coordination.

Phase 4 should add runtime controls without rewriting or weakening the existing Agent, checkpoint, queue, lease, and task-execution foundations.

## Proposed decisions

These decisions are proposals for review and implementation planning; they are not accepted until reviewed.

### 1. Preserve the modular-monolith boundary
- Keep the runtime in the existing Python package.
- Reuse existing Agent, CheckpointStore, RunQueue, WorkerLeaseStore, TaskExecutionEngine, and observability contracts.
- Keep infrastructure behind injected protocols.
- Do not introduce a web framework, message broker, container orchestrator, or distributed database into the core package.
- Keep SQLite explicitly documented as a local/single-host backend.

### 2. Separate runtime control from Agent conversation state
- Keep AgentRunState and RunStatus as the durable conversation/checkpoint model.
- Introduce a small runtime-control model for cancellation requests, deadlines, and execution limits rather than overloading checkpoint fields with transient process-local signals.
- Check controls at safe points: before provider calls, before tool execution, and before checkpoint/result commits.
- Cancellation is cooperative. It prevents starting subsequent work and is observed at safe points; it does not promise to terminate an already-running synchronous function or network call.
- A cancelled run must not be reported as completed. Durable terminal-state mapping and interrupted-run recovery require explicit implementation and tests before becoming public behavior.

### 3. Make time budgets explicit
- Use monotonic time for in-process deadline calculations.
- Persist an absolute UTC deadline only when cross-process continuation is required; recompute remaining time after restart and treat an expired deadline as expired.
- Distinguish per-operation timeout from total run deadline.
- Do not claim a timeout can stop arbitrary synchronous tool code. Hard execution limits require a separately isolated process/container boundary and are outside the first runtime slice.

### 4. Add async execution as a native contract, not a superficial wrapper
- Define async provider/tool execution contracts only where the implementation can await real asynchronous operations.
- Do not implement async execution by calling synchronous Agent methods directly on the event loop.
- Any compatibility adapter for synchronous providers/tools must document that cancellation cannot stop the underlying blocking operation.
- Preserve existing synchronous APIs and tests.

### 5. Bound concurrency and lifecycle ownership
- Runtime admission must have explicit limits for active runs and queued work.
- Capacity acquisition and release must be exception-safe and cancellation-safe.
- Runtime shutdown must stop accepting new work, request cooperative cancellation or drain according to policy, wait only up to a configured grace period, and report unfinished work without falsely marking it complete.
- Queue/lease fencing remains authoritative for durable ownership; local semaphores are only process-local capacity controls.

### 6. Preserve delivery and side-effect semantics
- Execution remains at-least-once where a process can fail after an external side effect but before durable result commit.
- Continue to require idempotency keys, downstream fencing, or reconciliation for external side effects.
- Never describe the runtime as exactly-once.
- Do not allow stale workers to commit results after lease/fencing ownership is lost.

### 7. Preserve observability and security guarantees
- Runtime lifecycle events should be metadata-only and use existing logging/trace/metrics abstractions.
- Telemetry remains optional and best-effort; telemetry failure must not alter execution outcome.
- Do not emit prompts, messages, tool arguments/results, credentials, or raw business payloads.
- Metrics dimensions remain bounded and low-cardinality.

## Proposed implementation sequence
1. Runtime control primitives: cancellation token, monotonic deadline/budget, and deterministic safe-point checks; no web framework and no forced thread termination.
2. Integrate controls into the synchronous Agent loop and add cancellation/deadline tests while preserving existing APIs.
3. Add native async provider and tool contracts plus an async Agent execution path; retain explicit sync compatibility.
4. Add bounded runtime admission and active-run tracking.
5. Add graceful shutdown/drain behavior and lifecycle observability.
6. Add end-to-end examples and operational documentation; assess process isolation only after the in-process contract is proven.

## Non-goals for the first Phase 4 iterations
- Multi-host distributed scheduling or replacing SQLite.
- Exactly-once external side effects.
- Force-killing Python threads.
- Adding FastAPI or another service framework to the core library.
- Kubernetes, broker, or vendor-specific deployment coupling.
- Multi-agent orchestration.

## Acceptance principles
- Every new lifecycle transition has deterministic tests, including cancellation races and exceptions.
- Existing sync Agent behavior remains backward compatible.
- No cancellation or timeout path may bypass lease/fencing checks or commit a false success.
- No unbounded task/run identifiers are introduced as metric labels.
- Documentation states clearly which operations are cooperative and which require process isolation.
