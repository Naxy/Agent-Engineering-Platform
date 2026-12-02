# Phase 6.5 · Fault-injection Acceptance

## Purpose

Prove that optional observability failures remain outside the durable execution
correctness boundary. Event callbacks, metric recorders, and OpenTelemetry
export paths are diagnostic only; queue rows, queue leases, worker leases,
fencing tokens, checkpoints, and the execution ledger remain authoritative.

## Deterministic fault matrix

The fault-injection tests run without a model provider, network, Collector, or
external telemetry backend.

| Injected fault | Expected durable behavior |
|---|---|
| Dispatch event callback raises | Dispatch continues; retry and completion behavior are unchanged |
| MetricsRecorder raises | Metric samples are dropped; retry and completion behavior are unchanged |
| Both callback and metrics recorder raise during run-lease contention | Queue retry remains pending; after the competing run lease is released, the next attempt completes |
| Both callback and metrics recorder raise during unknown tool outcome | Task is dead-lettered once; the dispatcher does not automatically replay the uncertain side effect |
| Both callback and metrics recorder raise while queue lease renewal is lost | Stale dispatcher cannot commit a checkpoint or finalize the queue task |
| OpenTelemetry span event recording raises | The dispatch event recorder contains the exception and returns normally |

The tests also assert the resulting queue/checkpoint states, not merely that no
exception escaped from a telemetry adapter.

## Existing ownership and recovery coverage reused

The broader suite continues to cover:

- concurrent queue claims and single-winner ownership
- claim expiry, takeover, and stale-owner fencing
- queue heartbeat renewal and renewal loss
- run-lease contention and loss
- retry budget exhaustion and dead-letter transition
- unknown tool outcome and manual reconciliation boundary
- shutdown drain and stop-claiming behavior
- dispatch event ordering and OpenTelemetry parent/child correlation

The Phase 6.5 additions specifically combine injected telemetry failures with
retry, unknown-outcome, and queue-lease-loss paths so that telemetry cannot
silently weaken those invariants.

## Operational interpretation

- Telemetry is best-effort. A failed event or metric may be missing; absence of
  telemetry is not evidence that a queue transition did not occur.
- Telemetry is not a durable audit log and is never a recovery source.
- A dead-letter caused by an unknown external tool outcome requires manual
  reconciliation before any replay. This phase does not provide exactly-once
  side effects.
- The OpenTelemetry provider and exporter lifecycle remains owned by the host.
  Exporter failures do not change queue or checkpoint state.
- SQLite remains a single-host durable queue/checkpoint/lease store. These
  tests do not claim multi-host scheduling or distributed transactions.

## Acceptance criteria

1. Event callback, metrics recorder, and OpenTelemetry event-export failures are
   isolated from task execution.
2. Run-lease contention still follows the existing retry path.
3. Unknown tool outcomes remain dead-lettered and are not automatically retried.
4. Queue lease loss still prevents stale checkpoint commits and queue
   finalization, even when telemetry also fails.
5. The full pytest suite and Ruff pass locally. GitHub Actions is currently
   unavailable, so local validation is recorded separately and is not described
   as a successful CI run.
