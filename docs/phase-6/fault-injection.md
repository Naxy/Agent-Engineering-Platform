# Phase 6.5 · Durable Dispatch Fault-Injection Acceptance

## Purpose

Verify that failures in best-effort observability components cannot change durable queue ownership, checkpoint fencing, retry/dead-letter decisions, or graceful shutdown behavior.

The tests use local SQLite stores, deterministic fake providers, and injected failures. They do not require a model API, telemetry Collector, network access, or an external exporter.

## Fault-injection coverage

| Failure / boundary | Expected behavior | Verification |
|---|---|---|
| Dispatch event callback raises | Callback failure is swallowed; successful Agent execution and queue completion continue | Async dispatcher callback-failure test |
| Metrics recorder raises | Metric export failure is swallowed; successful Agent execution and queue completion continue | Async dispatcher metrics-recorder failure test |
| Event callback and metrics recorder both raise while queue lease is lost | Telemetry failures do not suppress the queue-lease guard; stale execution cannot commit a completed checkpoint or finalize the claimed task | Async dispatcher telemetry/fencing test |
| Queue lease renewal returns no claim | Dispatcher reports lease loss and refuses stale finalization | Existing queue-lease-loss regression test |
| Run lease is already owned by another worker | Dispatch is retried; after the lease is released a later attempt can complete | Existing run-lease-contention test |
| Tool execution outcome is unknown | Task is dead-lettered for manual reconciliation; no automatic replay is attempted | Existing unknown-tool-outcome test |
| Shutdown begins during active execution | New claims stop and active work drains before shutdown returns | Existing shutdown/drain tests |
| OpenTelemetry span event export raises | Recorder catches the telemetry exception; it does not escape to the dispatcher caller | OpenTelemetry dispatch recorder failure test |

## Safety invariants

1. Queue state, queue lease token, worker lease, fencing token, checkpoint, and execution ledger remain the correctness and recovery sources of truth.
2. Event callbacks, metric recorders, and OpenTelemetry span recording are best-effort only. They are not durable audit records.
3. Telemetry failures must never grant an expired queue claim or stale worker permission to write a checkpoint or finalize a task.
4. Unknown external tool outcomes remain dead-letter/manual-reconciliation cases. Observability failure does not make an uncertain side effect safe to retry.
5. Shutdown remains drain-only: stop new claims and wait for active dispatches. It does not forcibly cancel provider/tool work.
6. Tests must not include prompt bodies, tool arguments/results, credentials, or raw exception text in telemetry assertions.

## Operational limits

- Queue lease loss can leave a task in `claimed` until its lease expires and another dispatcher reclaims it. The old dispatcher must not complete it.
- A checkpoint may remain `RUNNING` after a queue lease is lost. A later valid owner reconciles from the durable checkpoint and execution ledger.
- An empty dead-letter listing means there are currently no rows to inspect; it does not imply that unknown outcomes should be retried automatically.
- OpenTelemetry SDK/exporter errors are intentionally isolated. A successful dispatch is not evidence that telemetry was exported successfully.

## Acceptance

Run the full local test suite and Ruff. Inspect queue summary, per-run status, and bounded dead-letter listing using the Phase 5 CLI. During the current GitHub Actions usage restriction, local verification is the accepted engineering gate; record it as local verification rather than claiming an Actions run passed.