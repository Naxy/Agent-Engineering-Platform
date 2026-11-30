# Async Runtime Graceful Shutdown and Drain

This document describes the implemented Phase 4.4 lifecycle contract. The first implementation
is deliberately drain-only: it stops new work and waits for active runs; it does
not automatically cancel active Agent tasks.

## Why a lifecycle wrapper

`AsyncAdmissionController.close()` already prevents new acquisitions and wakes
admission waiters. Existing permits remain valid and are released by
`AsyncAgent` in its `finally` path. Graceful shutdown composes this behavior
with a condition-based wait for active permits to reach zero. The controller
exposes this as `wait_for_idle()`; the lifecycle runs one shared drain task so
completion is independent of any individual caller's timeout or cancellation.

The lifecycle is process/event-loop local. It is not a distributed shutdown
coordinator and does not replace the durable RunQueue, worker leases, or fencing.

## State machine

```text
RUNNING --shutdown() / close admission--> DRAINING
DRAINING --active permits reach zero--> STOPPED
DRAINING --drain timeout--> DRAINING (raise RuntimeDrainTimeout)
```

- `RUNNING`: new runs may acquire admission permits.
- `DRAINING`: admission is closed; existing runs may finish and release permits.
- `STOPPED`: no active permits remain and the drain completed.

There is no transition back to RUNNING. A timed-out shutdown remains DRAINING;
calling shutdown again or awaiting wait_closed can continue observing the drain.

## API contract

The public API provides:

- `AsyncRuntimeLifecycle(admission_controller)`
- `state` for the current lifecycle state.
- `shutdown(timeout=None)` to close admission and await active permits.
- `wait_closed(timeout=None)` to await STOPPED; it may be called before shutdown begins.
- `RuntimeDrainTimeout` when a finite grace period expires before the active
  permit count reaches zero.

Timeouts must be finite, non-negative numbers (excluding booleans). A timeout
bounds only the caller's wait; it does not cancel active runs or the shared drain.
Concurrent shutdown calls are idempotent and await one shared background drain task.
A caller timeout or cancellation does not cancel that task. `wait_closed()` called
while RUNNING waits for shutdown to begin, then for STOPPED.

## Host shutdown sequence

1. Stop external ingress (HTTP server, scheduler, message consumer) in the host.
2. Call lifecycle shutdown; this closes admission and wakes admission waiters.
3. Allow active AsyncAgent runs to finish and release their permits.
4. If the grace period expires, record/report incomplete drain and keep the
   lifecycle in DRAINING. The host chooses whether to extend the grace period,
   signal cooperative RunControl cancellation through separately retained
   references, or terminate the process under its own policy.
5. Once drain completes, flush optional telemetry/exporters separately, then
   finish host process shutdown.

The runtime lifecycle does not own ingress or telemetry providers.

## Cancellation and recovery semantics

The first version is drain-only and never calls `asyncio.Task.cancel()` on active
Agent tasks. A host may independently request cooperative cancellation using
`RunControl`, but the lifecycle does not discover or retain those tokens.

Cooperative cancellation is observed only at Agent safe points. By contrast,
`asyncio.Task.cancel()` can interrupt an awaited async tool. If that tool has
already caused an external side effect, its outcome may be unknown; the existing
execution ledger and recovery rules must prevent blind retries. Synchronous
provider/tool calls cannot be safely force-killed.

An unfinished run is not marked COMPLETED merely because shutdown was requested
or a drain timeout occurred. Checkpoint and ledger states remain authoritative
for later recovery. Execution remains at-least-once where external side effects
cannot be atomically committed with local state.

## Operational boundaries

- One lifecycle and admission controller per event loop/process.
- Durable backlog stays in RunQueue; worker leases/fencing govern worker
  ownership.
- No cross-host coordination, process killing, or hard execution timeout.
- No automatic OpenTelemetry flush; optional telemetry must remain best-effort
  and must not block core lifecycle state transitions.
