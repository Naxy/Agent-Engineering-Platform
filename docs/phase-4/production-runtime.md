# Phase 4 · Agent Production Runtime

> **Milestone status:** Implementation complete; awaiting owner review. See the [Phase 4 acceptance report](acceptance.md) for the evidence and remaining manual smoke-test option.

## Goal

Evolve the existing Agent and task-execution foundations into a runtime with explicit execution controls, bounded resource usage, predictable lifecycle management, and safe shutdown. Keep the project as a modular monolith with injected infrastructure contracts; do not prematurely split it into microservices.

## Existing foundation

Phase 1–3 already provide:
- Synchronous Agent loop and provider/tool contracts.
- Checkpoint and resume, plus a durable tool-execution ledger.
- Persistent run queue, worker leases, heartbeat, fencing, retry and dead-letter behavior.
- Task DAG planning and leased task execution.
- Evaluation, structured logs, traces, metrics, optional OpenTelemetry SDK, and OTLP Collector integration.

The existing queue and SQLite stores are local/single-host foundations, not a multi-host distributed runtime. Tool execution remains in-process and synchronous in the current Agent API.

## Workstreams

### 4.1 Runtime control primitives

Introduce explicit cooperative cancellation and total-run deadline/budget abstractions. Use monotonic time for in-process checks. Define safe points before provider requests, tool execution, and durable state transitions. Keep durable conversation checkpoints separate from process-local control signals.

Acceptance:
- Cancellation and deadline behavior is deterministic and testable.
- Cancellation is not reported as successful completion.
- Existing synchronous API remains compatible.
- Blocking synchronous work is not falsely described as forcibly cancellable.

### 4.2 Native async Agent execution

Add a distinct `AsyncAgent` API, native async provider protocol, and async tool registry. Provider and tool operations must be genuinely awaitable; do not wrap the synchronous Agent loop or use `asyncio.to_thread()` as an implicit fallback. Keep all existing synchronous APIs intact.

The initial async slice may reuse synchronous checkpoint and execution-ledger protocols. Their local/SQLite implementations can briefly block the event loop; this limitation must be explicit. Async provider/tool I/O must not block the event loop. A future async persistence contract is a separate evolution.

Cooperative `RunControl` cancellation and `asyncio.Task.cancel()` are distinct. Cancellation of an in-flight async tool can leave an unknown external outcome; the execution ledger must prevent blind re-execution. Successful tool results must be durably recorded before observing a pending cooperative cancellation at the next safe point.

Acceptance:
- Async provider/tool operations are natively awaited and the event loop remains responsive during those operations.
- No hidden synchronous Agent/provider/tool fallback exists.
- Sync API remains backward compatible.
- Cooperative cancellation and asyncio task cancellation have distinct tests and documented semantics.
- Unknown tool outcomes are not automatically retried.
- Synchronous store blocking limitations and at-least-once side-effect semantics are explicit.

### 4.3 Bounded runtime admission and concurrency

Add process-local active-run limits and admission policy. Reuse persistent queue/lease ownership for durable work; do not confuse a local semaphore with distributed coordination.

Acceptance:
- Capacity is always released after success, failure, or cancellation.
- Saturation behavior is explicit (reject, wait, or queue).
- Admission is acquired/released safely across success, failure, and cancellation; shared providers/tools must independently be concurrency-safe or isolated.

### 4.3.1 Async admission controller and AsyncAgent integration

An opt-in, process-local AsyncAdmissionController bounds active permits, optionally bounds waiters, and supports wait, reject, timeout, and close semantics. Injecting it into AsyncAgent gates run, run_with_result, and resume; existing behavior remains unchanged without injection. It does not coordinate across processes or hosts and does not replace the durable run queue or worker leases. Admission bounds concurrency but does not make shared providers/tools concurrency-safe; those dependencies must support concurrent use or be isolated. See [async admission control](async-admission.md) and [ADR-0028](../decisions/ADR-0028-async-runtime-admission.md).

### 4.4 Graceful shutdown and draining

Compose the process-local admission controller with an explicit runtime lifecycle. Shutdown closes admission, wakes waiters, and drains active permits with an optional grace timeout. The first implementation is drain-only: it does not retain task handles or automatically invoke cooperative or asyncio cancellation. A timeout leaves the lifecycle in DRAINING and reports incomplete shutdown; it never marks active work complete. See [graceful shutdown and drain](graceful-shutdown.md) and [ADR-0029](../decisions/ADR-0029-async-runtime-graceful-shutdown.md).

Acceptance:
- Shutdown is idempotent and concurrent callers do not corrupt lifecycle state.
- New admission is closed before draining; active permits remain valid until released.
- Drain timeout is bounded and leaves the lifecycle recoverable in DRAINING.
- In-flight tasks are not silently cancelled or marked completed.
- Lease ownership and checkpoint/ledger consistency remain intact.

### 4.5 Operational integration

Implemented the runnable end-to-end example at `examples/async_runtime_end_to_end.py` and the operational guide at [runtime operations](runtime-operations.md). The example composes the native async provider, async tool registry, AsyncAgent, admission controller, and graceful lifecycle. The guide covers startup ordering, saturation handling, shutdown/drain, recovery, telemetry boundaries, and process-local operational signals. Keep service frameworks in host applications rather than the core.

Acceptance:
- A runnable example composes provider, tools, AsyncAgent, admission, and lifecycle.
- The provider remains open until active runs have drained.
- Offline tests verify that AsyncAgent permit release completes the lifecycle drain.
- Startup, saturation, shutdown, timeout, recovery, and telemetry boundaries are documented.

## Engineering sequence

1. Complete 4.1 runtime-control primitives and synchronous Agent integration.
2. Define and review ADR-0027 for native async execution.
3. Add async provider/tool contracts and deterministic tests.
4. Add the independent AsyncAgent loop with checkpoint, ledger, cancellation, and deadline coverage.
5. Add an optional native async provider integration and runnable example.
6. Add concurrency/admission and graceful shutdown in separate PRs.
7. Add the runnable operational integration example and host operations guide.
8. Complete Phase 4 end-to-end acceptance and update project status/versioning.

## Important semantic constraints

- Execution is at-least-once when external side effects cannot be atomically committed with local state.
- Idempotency keys, downstream fencing, and/or reconciliation remain required for side-effecting tools.
- Python threads cannot be safely force-killed. Hard isolation/time limits require a process/container boundary and are not part of the first slice.
- SQLite implementations remain single-host/local infrastructure.
- Observability is optional, metadata-only, low-cardinality, and best-effort.
