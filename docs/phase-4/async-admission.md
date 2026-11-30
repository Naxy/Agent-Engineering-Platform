# Async Runtime Admission Control

AsyncAdmissionController is an opt-in, process-local capacity gate for native
async runtime work. It does not change AsyncAgent behavior unless a host
application explicitly acquires a permit around a run.

```python
import asyncio

from agent_engineering import AsyncAdmissionController


async def main() -> None:
    admission = AsyncAdmissionController(max_concurrent=8, max_waiters=32)
    async with await admission.acquire(timeout=5.0):
        # Run one AsyncAgent operation here.
        ...

    await admission.close()


asyncio.run(main())
```

## Saturation policy

- Default wait=True: wait for capacity.
- wait=False: raise AdmissionRejected immediately when saturated.
- timeout=...: bound only time spent waiting for admission; it is not an Agent
  run deadline or provider request timeout.
- max_waiters: optionally reject new waiters when the in-memory waiting
  population reaches the configured bound.

## Lifecycle and semantics

Use the permit as an async context manager so success, exceptions, and task
cancellation release capacity. Explicit release() is idempotent. Call close()
to stop admission and wake waiters; acquired permits remain valid and must
still be released. Shutdown/drain orchestration is a separate Phase 4.4 workstream.

The controller is scoped to one event loop/process. Multiple controller
instances, processes, or hosts do not coordinate. For durable backlog and
worker ownership, use the existing RunQueue and lease/fencing mechanisms; do
not treat this local capacity gate as distributed coordination. Waiter ordering
is not guaranteed to be FIFO.

The controller exposes active, waiting, and closed snapshots for local
operational inspection. These are not automatically exported as telemetry; any
future metrics integration must preserve the project's low-cardinality,
metadata-only telemetry policy.
