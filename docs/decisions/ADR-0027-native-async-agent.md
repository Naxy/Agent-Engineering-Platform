# ADR-0027: Native Async Agent Execution

- Status: Proposed
- Date: 2026-11-30
- Scope: Phase 4.2 · Native Async Agent

## Context

The current runtime has a synchronous `LLMProvider.complete()`, synchronous `ToolRegistry.execute()`, and a synchronous Agent loop. The runtime-control layer already provides cooperative `RunControl` checks and monotonic deadlines. Wrapping the synchronous Agent in `asyncio.to_thread()` would not create native async I/O and would make cancellation semantics misleading.

The platform also has synchronous checkpoint and execution-ledger contracts. SQLite implementations perform blocking local I/O. These contracts are durable and useful, but calling them directly from an event loop can briefly block that loop.

## Decisions

### 1. Add a distinct native async API

- Define `AsyncLLMProvider` with an `async complete(...)` method.
- Define an async tool model and `AsyncToolRegistry`; registered handlers must be awaitable callables and execution awaits them directly.
- Add `AsyncAgent` as a distinct API (initially in `async_agent.py`).
- Do not implement `AsyncAgent` by invoking `Agent.run()`, `asyncio.to_thread()`, or a synchronous provider/tool adapter.
- Keep the existing `Agent`, `LLMProvider`, `ToolRegistry`, and synchronous provider clients unchanged and backward compatible.
- Do not silently accept synchronous handlers in the async registry. Any future explicit sync bridge must be separately named and document that cancellation cannot stop the underlying synchronous operation.

### 2. Keep provider-independent core contracts dependency-free

- Async protocols, async tool definitions/registry, and `AsyncAgent` use the Python standard library only.
- Implement an optional native async OpenAI HTTP client in a separate integration module using an async HTTP dependency (initial candidate: `httpx`).
- Put the client dependency in an optional extra (for example, `async-openai`); importing the core package must not require `httpx`.
- Reuse the existing normalized `Message` and `ToolCall` models and provider request/response semantics where possible. Provider-specific continuation state must remain explicit and serializable if checkpoint resume requires it.

### 3. Separate cooperative RunControl from asyncio task cancellation

- `RunControl` remains a cooperative application-level signal checked at safe points before provider calls, before tool calls, and before terminal checkpoint commits.
- Native `asyncio.Task.cancel()` is a separate execution cancellation mechanism. Do not translate it into a successful result or swallow `asyncio.CancelledError`.
- Propagate `asyncio.CancelledError` after preserving any already-committed durable evidence. Do not make claims that cancelling an await can roll back a remote request or external side effect.
- A cancelled provider await has no response to checkpoint; the latest durable checkpoint remains the recovery boundary.
- If an async tool is cancelled while in flight, leave its execution-ledger record RUNNING unless a definitive outcome was durably recorded. On recovery, the existing ledger semantics must treat this as an unknown outcome and prevent blind re-execution.

### 4. Preserve tool side-effect evidence and at-least-once semantics

- Start the execution-ledger record before invoking a tool.
- On normal tool completion, serialize the result and persist ledger success before appending/checkpointing the tool message.
- Only after durable tool-result evidence is recorded should the Agent observe a pending cooperative `RunControl` cancellation at the next safe point.
- If cancellation or process failure occurs after the external side effect but before durable success is committed, the outcome remains unknown. Require idempotency keys, downstream fencing, or reconciliation; do not claim exactly-once execution.

### 5. Reuse durable contracts carefully

- Initially reuse `CheckpointStore` and `ExecutionLedger` contracts to avoid duplicating persistence semantics.
- These methods are synchronous. SQLite-backed calls may briefly block the event loop; document this limitation and do not describe the first AsyncAgent as fully non-blocking when synchronous stores are configured.
- Do not hide synchronous storage calls in thread pools in the first slice. A future async persistence protocol and native async stores can be introduced as a separate, measured evolution.
- Context compaction currently uses synchronous `ContextManager` and summarization contracts. The first AsyncAgent slice must either omit automatic compaction explicitly or introduce a genuinely async summarizer contract; it must not call a blocking summarizer while claiming a fully non-blocking loop.

### 6. Lifecycle, timeout, and observability

- Use monotonic run deadlines and check remaining budget at safe points.
- Pass remaining timeout budget to native async providers where supported; distinguish provider request timeout from total run deadline.
- Do not forcibly cancel an in-flight tool merely because the cooperative run deadline expires. Native task cancellation remains caller-controlled and has the unknown-outcome semantics above.
- Reuse metadata-only runtime events and existing tracing/metrics contracts where practical. Telemetry remains optional and best-effort.
- Do not add prompt, message, tool argument/result, credential, or raw payload data to telemetry.

## Initial implementation slices

1. Add async provider protocol, async tool contracts/registry, and deterministic unit tests. No third-party runtime dependency.
2. Add the independent `AsyncAgent` loop with checkpoint and execution-ledger integration, RunControl safe points, asyncio cancellation tests, and sync-store limitations documented.
3. Add an optional native async OpenAI client and a runnable example using the optional dependency.
4. Add async context summarization and async persistence only if measured requirements justify them.

## Acceptance criteria

- Async provider and tool operations are awaited natively; the event loop remains responsive during those operations.
- The async API does not invoke synchronous Agent/provider/tool methods as a hidden fallback.
- Existing synchronous APIs and tests remain unchanged.
- Cooperative RunControl cancellation and asyncio task cancellation have distinct, tested semantics.
- A cancelled in-flight tool cannot be blindly retried when its outcome is unknown.
- Successful tool results are durably recorded before the next cooperative cancellation check.
- Documentation clearly states that synchronous checkpoint/ledger implementations may block briefly and that external side effects are not transactional.
