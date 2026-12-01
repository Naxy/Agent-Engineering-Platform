# Phase 6.1 · Durable Dispatch Events

## Purpose

The dispatcher exposes an optional synchronous event callback so hosts can observe durable queue lifecycle transitions without coupling the core runtime to a telemetry vendor or backend.

```python
from agent_engineering import DispatchEvent, DispatchEventType

events: list[DispatchEvent] = []

dispatcher = AsyncRunDispatcher(
    queue=queue,
    agent=agent,
    worker=worker,
    owner_id="dispatcher-a",
    event_handler=events.append,
)
```

## Event contract

`DispatchEvent` is immutable and contains metadata only:

- `event_type`: stable `DispatchEventType` value
- `timestamp`: timezone-aware ISO-8601 timestamp
- `dispatcher_id`, `worker_id`
- `run_id`, `attempt`, `queue_lease_token` when a queue task is known
- `status`, `error_type`, `duration_ms` when applicable

The initial event set covers claim acquisition, dispatch start/completion, retry scheduling, dead-lettering, queue lease loss, run lease contention/loss, and dispatcher draining/stopped.

No user input, prompt, message body, tool arguments/results, raw exception text, or credentials are included. IDs and fencing tokens are diagnostic event fields, not metric dimensions.

## Failure isolation

The callback is optional. Exceptions raised by the callback are swallowed and do not alter queue claims, lease renewal, checkpoint writes, retries, dead-lettering, or finalization. The callback runs synchronously on the dispatcher event loop; hosts should keep handlers fast and enqueue/export events elsewhere if their backend can block.

The event callback is best-effort telemetry, not a durable audit log. A process crash may occur before an event is emitted or exported. Queue state, checkpoints, leases, and execution ledger remain the source of truth for recovery.

## Scope

This slice adds the event contract and dispatcher instrumentation only. Queue aggregate metrics, queue summary inspection, OpenTelemetry correlation, and expanded fault-injection coverage are subsequent Phase 6 slices.
