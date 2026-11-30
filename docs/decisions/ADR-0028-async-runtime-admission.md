# ADR-0028: Process-Local Async Runtime Admission Control

- Status: Proposed
- Date: 2026-11-30
- Scope: Phase 4.3 · Async runtime capacity admission

## Context

The platform has a native async Agent and provider/tool contracts. Callers can
launch arbitrarily many coroutines unless the host application imposes a limit.
Unbounded concurrency can exhaust provider connections, memory, or downstream
capacity. The persistent run queue and worker leases provide durable ownership,
but are not a per-event-loop concurrency gate for direct AsyncAgent callers.

## Decision

Add a dependency-free AsyncAdmissionController for one asyncio event loop/process.
It is opt-in and does not implicitly mutate AsyncAgent or global package behavior.

- max_concurrent is a required positive integer.
- max_waiters optionally bounds waiting callers.
- Saturated callers can wait, reject immediately, or provide an admission timeout.
- Closing admission rejects new callers and wakes current waiters. Acquired
  permits remain valid and must still be released.
- Permits are async context managers and support idempotent explicit release.
- Cancellation of a waiting task removes it from the waiter count. Cancellation
  of an admitted task is safe when the permit is used as an async context manager.
- Capacity is process/event-loop local, not shared between processes or hosts.
- AsyncAgent may receive the controller through explicit constructor injection;
  each run and resume acquires one permit and releases it in a finally path.
  Without injection, AsyncAgent behavior remains backward compatible.
- The controller does not schedule work, persist waiters, or replace RunQueue,
  WorkerLeaseStore, fencing, or task execution ownership.
- Waiter ordering is not guaranteed to be FIFO in this initial implementation.

## Consequences

Admission limits simultaneous runs but does not make shared providers or tools
concurrency-safe. A provider shared by concurrent runs must support concurrent
calls and isolate per-run mutable continuation state; otherwise hosts should use
separate provider/AsyncAgent instances sharing one admission controller.

The host can bound concurrent AsyncAgent runs without adding a web framework or
third-party dependency. Hosts needing durable backlog should enqueue work in the
existing RunQueue and let workers acquire local admission before execution.
A future runtime facade may compose admission with AsyncAgent and graceful
shutdown, but that integration is deliberately separate from this primitive.

## Validation

Tests cover the active concurrency ceiling, immediate rejection, bounded
waiters, admission timeout, waiter cancellation, holder cancellation, idempotent
release, and close/wakeup behavior.
