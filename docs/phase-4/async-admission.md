# Async Runtime Admission Control

`AsyncAdmissionController` is an opt-in, process-local capacity gate for native
async runtime work. It can be used directly with permits or injected into
`AsyncAgent` to gate every new run and resume operation.

## Integrate with AsyncAgent

```python
import asyncio

from agent_engineering import (
    AsyncAdmissionController,
    AsyncAgent,
    AsyncToolRegistry,
    AsyncOpenAIResponsesClient,
)


async def main() -> None:
    admission = AsyncAdmissionController(max_concurrent=8, max_waiters=32)
    async with AsyncOpenAIResponsesClient() as provider:
        agent = AsyncAgent(
            provider=provider,
            tools=AsyncToolRegistry(),
            admission_controller=admission,
        )
        answer = await agent.run("Summarize the latest report", admission_timeout=5.0)
        print(answer)
        await admission.close()


asyncio.run(main())
```

The same controller can be shared by multiple AsyncAgent instances in the same
event loop/process. Both `run()` / `run_with_result()` and `resume()` acquire
capacity before creating/loading run execution state and release it after
success, failure, cooperative cancellation, or `asyncio.Task.cancel()`.

## Saturation policy

- Default `admission_wait=True`: wait for capacity.
- `admission_wait=False`: raise `AdmissionRejected` immediately when saturated.
- `admission_timeout=...`: raise `AdmissionTimeout` if the admission wait exceeds
  the configured duration. This bounds only the wait for capacity; it is not an
  Agent run deadline or provider request timeout.
- `max_waiters`: optionally reject new waiters when the in-memory waiting
  population reaches the configured bound.

Per-call admission options require an `admission_controller` configured on the
AsyncAgent. Without a controller, existing AsyncAgent behavior remains
unchanged. `initialize_run()` only prepares a durable checkpoint for externally
queued work and does not consume an active-run permit; `resume()` acquires one
when execution actually starts.

## Lifecycle and semantics

The controller is scoped to one event loop/process. Multiple controller
instances, processes, or hosts do not coordinate. For durable backlog and
worker ownership, use the existing RunQueue and lease/fencing mechanisms; do
not treat this local capacity gate as distributed coordination. Waiter ordering
is not guaranteed to be FIFO.

The permit is released in a `finally` path, including when an Agent coroutine
is cancelled. Closing admission rejects new runs and wakes waiters; already
active runs continue and release their permits normally. Graceful drain/cancel
policy is a separate Phase 4.4 workstream.

Admission bounds the number of simultaneous runs; it does not make arbitrary
shared dependencies concurrency-safe. An AsyncLLMProvider shared by concurrent
runs must support concurrent calls and isolate any per-run mutable continuation
state. Otherwise, use separate provider/AsyncAgent instances that share the same
admission controller. Async tool handlers must likewise protect their own shared
mutable resources.

The controller exposes active, waiting, and closed snapshots for local
operational inspection. These are not automatically exported as telemetry; any
future metrics integration must preserve the project's low-cardinality,
metadata-only telemetry policy.
