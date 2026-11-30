# ADR-0029: Process-Local Async Runtime Graceful Shutdown

- Status: Accepted
- Date: 2026-11-30
- Scope: Phase 4.4 · Async runtime lifecycle and draining

## Context

Phase 4.3 provides an opt-in process-local `AsyncAdmissionController`. Closing
admission rejects new callers and wakes waiters, while already acquired permits
remain valid. The platform does not yet provide one lifecycle abstraction that
coordinates admission closure with waiting for active runs to finish.

A production host needs a predictable shutdown boundary: stop accepting work,
allow in-flight runs to finish within a grace period, and report incomplete
shutdown without corrupting checkpoints or pretending that unfinished work
completed.

## Decision

Introduce a small, dependency-free `AsyncRuntimeLifecycle` that composes an
existing `AsyncAdmissionController`; it does not own or replace the queue,
worker leases, Agent, provider, or tool registry.

### Lifecycle and shutdown behavior

- Lifecycle states are `RUNNING`, `DRAINING`, and `STOPPED`.
- Shutdown first closes admission. New acquisitions fail with
  `AdmissionClosed`; existing waiters are woken and fail; active permits remain
  valid.
- Shutdown then waits for the admission controller's active permit count to
  reach zero. A condition-based notification is required; do not poll or sleep.
- An optional finite non-negative timeout bounds the drain wait. Timeout raises
  a dedicated `RuntimeDrainTimeout` and leaves the lifecycle in `DRAINING`.
  It does not mark the runtime stopped or cancel active tasks.
- A later shutdown/wait call may continue waiting after a timeout. Once all
  permits are released, the lifecycle transitions to `STOPPED`.
- Shutdown is idempotent. Concurrent shutdown callers share the same lifecycle
  outcome; a caller's timeout must not cancel the underlying drain for others.
- `wait_closed()` allows a host to await the terminal `STOPPED` state.
- State transitions and active/waiting counts are process-local diagnostics,
  not durable state or distributed coordination.

### Cancellation policy

The first implementation is drain-only. It does not retain task handles, call
`asyncio.Task.cancel()`, or automatically signal per-run `RunControl` tokens.
Hosts may separately signal cooperative cancellation through their own run
control references, but that policy is outside this lifecycle primitive.

This distinction is intentional:

- `RunControl` is cooperative and observed only at defined Agent safe points.
- `asyncio.Task.cancel()` injects cancellation into coroutine execution and can
  interrupt an async tool after an external side effect has started.
- Cancelling an in-flight async tool may leave its external outcome unknown.
  Existing checkpoint/ledger recovery rules remain authoritative; never retry
  an unknown side effect blindly.
- Synchronous provider/tool work cannot be safely force-killed.

### Scope and integration

- One lifecycle coordinates one admission controller in one event loop/process.
- The controller is treated as lifecycle-owned for closure; hosts should not
  independently close/reopen it behind the lifecycle.
- Durable queued work remains in `RunQueue`; worker leases and fencing continue
  to govern ownership and recovery.
- The runtime lifecycle does not imply cross-process or multi-host shutdown.
- Telemetry/exporter flush and shutdown are separate integrations; failures in
  optional telemetry must not prevent core runtime drain or state transitions.

## Consequences

Hosts get a reusable, framework-independent shutdown primitive with bounded
drain semantics. A timeout is an observable incomplete shutdown, not permission
to discard active work. The host remains responsible for process termination
policy after the grace period expires.

The design avoids hidden task cancellation and preserves the platform's
at-least-once side-effect semantics. It also keeps future task-cancellation
policies explicit and independently reviewable.

## Implementation and validation

Implemented by `AsyncRuntimeLifecycle`, `RuntimeState`, and
`RuntimeDrainTimeout` in `agent_engineering.runtime_lifecycle`. The admission
controller exposes `wait_for_idle()` using its existing condition notification.
One lifecycle-owned background drain task makes completion independent of any
individual caller's timeout or cancellation; callers await it through
`asyncio.shield()`. `wait_closed()` may be called before shutdown and waits for
the lifecycle to enter DRAINING and then reach STOPPED.

Tests cover admission closure and waiter wakeup, drain after
active permits finish, immediate stop when idle, timeout without false STOPPED
state, successful retry after timeout, concurrent/idempotent shutdown calls,
wait_closed behavior, and cancellation of a waiting shutdown caller without
corrupting lifecycle state.
