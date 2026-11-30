# Phase 4 · Agent Production Runtime Acceptance Report

**Status:** Implementation complete; awaiting Phase 4 milestone review  
**Baseline:** `main` at `2ed5f2dd14589d04ca3cf1eab4e9806dfa2a0bba`  
**CI:** GitHub Actions run `46444473659` — 334 tests passed; Ruff passed  
**Scope:** Phase 4.1–4.5

## 1. Acceptance summary

Phase 4 evolves the existing Agent and task-execution foundation into a native
async runtime with explicit execution control, bounded process-local admission,
graceful draining, and host-level operational guidance.

| Workstream | Delivered capability | Automated evidence |
|---|---|---|
| 4.1 Runtime control | `CancellationToken`, monotonic `RunDeadline`, `RunControl`; safe-point integration with Agent run/resume | `tests/test_runtime_control.py`, cancellation and resume cases in `tests/test_agent.py` |
| 4.2 Native async Agent | Independent `AsyncAgent`, native async provider/tool contracts, checkpoint and execution-ledger integration, optional async OpenAI Responses and Chat Completions adapters | `tests/test_async_agent.py`, `test_async_provider.py`, `test_async_tools.py`, `test_async_openai.py` |
| 4.3 Admission | Process-local `AsyncAdmissionController`, active and waiter limits, wait/reject/timeout/close, AsyncAgent run/resume integration | `tests/test_admission.py` and admission cases in `tests/test_async_agent.py` |
| 4.4 Graceful shutdown | `AsyncRuntimeLifecycle`, RUNNING → DRAINING → STOPPED, shared drain task, caller-isolated timeout/cancellation, `wait_closed()` | `tests/test_runtime_lifecycle.py` |
| 4.5 Operations | Runnable integration example, startup/shutdown/recovery guide, metadata-only operational event logging | `examples/async_runtime_end_to_end.py` and AsyncAgent/lifecycle integration test |

## 2. Verified quality gates

The latest merged main commit is `2ed5f2d` (PR #48). The post-merge GitHub
Actions run completed successfully:

- Full pytest suite: **334 passed**
- Ruff: **All checks passed**
- Main branch HEAD was verified equal to the merge commit.

The test suite includes cancellation behavior, monotonic deadline validation,
native async provider/tool execution, task cancellation and unknown tool
outcomes, checkpoint recovery, admission saturation and permit release,
concurrent shutdown, drain timeout/retry, and AsyncAgent-to-lifecycle draining.

## 3. Production semantics and explicit boundaries

The following are intentional first-version boundaries, not hidden guarantees:

1. **Process-local coordination.** Admission and lifecycle state are local to
   one event loop/process. They do not provide cross-process or cross-host
   coordination.
2. **Durable work ownership remains separate.** RunQueue, worker leases, and
   fencing remain responsible for durable backlog and worker ownership.
3. **Drain-only shutdown.** The lifecycle closes admission and waits for active
   permits. It does not retain task handles or automatically call
   `asyncio.Task.cancel()`.
4. **Cancellation semantics differ.** Cooperative `RunControl` cancellation
   occurs at Agent safe points. Task cancellation can interrupt an async tool
   after an external side effect, leaving an unknown outcome that must be
   reconciled before retry.
5. **Persistence can block.** Existing synchronous checkpoint and execution
   ledger implementations may briefly block the event loop; a native async
   persistence contract is not part of this phase.
6. **Dependency concurrency is explicit.** Admission limits simultaneous runs
   but does not make a shared Provider or Tool concurrency-safe. Shared mutable
   continuation state must be isolated or protected.
7. **Host owns resource ordering.** The host stops ingress, drains the runtime,
   then closes provider clients and flushes optional telemetry separately.
8. **No hard kill guarantee.** Synchronous provider/tool calls cannot be safely
   force-killed by Python task cancellation.

See [runtime operations](runtime-operations.md),
[graceful shutdown](graceful-shutdown.md), and
[native async Agent](native-async-agent.md) for details.

## 4. Manual smoke test

CI validates the runtime integration with deterministic offline providers; it
does not make live calls to an OpenAI-compatible endpoint. For a live smoke
test, configure credentials locally (never commit them):

```bash
pip install -e ".[async-openai]"
```

Set `OPENAI_API_KEY` and `OPENAI_MODEL` in the environment or an untracked
repository-root `.env` file, then run:

```bash
python examples/async_runtime_end_to_end.py
```

Expected behavior:

- The async Agent uses the configured Chat Completions provider by default and requests the `multiply` tool.
- The example requests graceful shutdown after the run starts.
- The active run is allowed to finish; the provider client remains open while
  draining.
- The lifecycle reaches STOPPED with zero active permits.
- The final answer is printed and no prompt/tool payload is emitted in event
  logs.

If the live smoke test is not run, the implementation and offline CI evidence
remain valid, but the external provider path has not been manually verified in
that environment.

## 5. Milestone decision

The engineering implementation and automated quality gates for Phase 4 are
complete. The remaining milestone action is review of this acceptance report
and, optionally, execution of the live smoke test in the target environment.

Phase 4 should be treated as accepted when the project owner is satisfied with
the documented semantics and operational boundaries. Subsequent work can then
start as a separately scoped Phase 5.
