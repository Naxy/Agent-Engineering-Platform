# Async Runtime Operations

This guide shows how a host application should assemble the Phase 4 runtime
components and operate them during normal startup and shutdown.

## Runnable end-to-end example

The repository includes
[`examples/async_runtime_end_to_end.py`](../../examples/async_runtime_end_to_end.py).
It wires together:

- `AsyncOpenAICompatibleChatClient` for native async Chat Completions model I/O (default), or `AsyncOpenAIResponsesClient` when the selected gateway supports Responses API.
- `AsyncToolRegistry` and an async function tool.
- `AsyncAdmissionController` for process-local concurrency limits.
- `AsyncAgent` for the execution loop.
- `AsyncRuntimeLifecycle` for close-admission and drain behavior.
- Metadata-only event logging without prompt, tool arguments, or tool results.

From the repository root:

```bash
pip install -e ".[async-openai]"
```

Set `DASHSCOPE_API_KEY` and `DASHSCOPE_MODEL` in the environment or an untracked
repository-root `.env` file. For DashScope Beijing, set
`DASHSCOPE_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1`.
The default `ASYNC_LLM_API=chat_completions` uses `/chat/completions`. To select
the existing Responses API adapter, set `ASYNC_LLM_API=responses` and configure
`OPENAI_API_KEY`, `OPENAI_MODEL`, and optionally `OPENAI_BASE_URL`. Then run:

```bash
python examples/async_runtime_end_to_end.py
```

The example requests graceful shutdown after the Agent run starts. The provider
client remains open until the run has drained; this ordering is important when
the host owns both runtime and provider resources.

## Startup

1. Load and validate configuration and credentials.
2. Create one `AsyncAdmissionController` for the event loop/process.
3. Create `AsyncRuntimeLifecycle` with that controller.
4. Create provider and tool dependencies, then inject the controller into each
   `AsyncAgent` that belongs to this runtime.
5. Start ingress (HTTP server, scheduler, or message consumer) only after the
   runtime is ready.

Choose `max_concurrent` based on provider quotas, downstream capacity, memory,
and the concurrency safety of shared dependencies. `max_waiters` can bound
in-memory demand; it is not a durable queue. Use the RunQueue and worker leases
for durable backlog and ownership.

## Request admission

- Waiting is the default. Set `admission_wait=False` to reject immediately
  when capacity is exhausted.
- Set `admission_timeout` to bound only the time spent waiting for a permit.
  It does not bound model/tool execution.
- Handle `AdmissionRejected`, `AdmissionTimeout`, and `AdmissionClosed`
  distinctly at the host boundary. They represent saturation, admission-wait
  expiry, and runtime shutdown respectively.

Admission is process-local. It does not coordinate across workers or hosts.

## Shutdown sequence

A host should own ingress and resource ordering:

1. Stop accepting new external requests and stop schedulers/consumers from
   producing more work.
2. Call `await lifecycle.shutdown(timeout=grace_seconds)`. This closes
   admission, wakes queued admission waiters, and waits for active permits.
3. If `RuntimeDrainTimeout` is raised, the lifecycle remains DRAINING and the
   shared drain continues. Report incomplete drain and apply host policy:
   extend the grace period, wait again, request cooperative cancellation through
   separately retained `RunControl` objects, or terminate the process.
4. Do not infer that timed-out runs completed. Preserve checkpoints and ledger
   state for recovery/reconciliation.
5. After `await lifecycle.wait_closed()`, close provider clients and other
   runtime-owned resources. Flush optional telemetry separately and
   best-effort; telemetry failure must not change runtime lifecycle state.

A caller timeout or cancellation does not cancel the shared drain task.
`asyncio.Task.cancel()` is not issued against active Agent runs by the lifecycle.

## Recovery and safety

- A graceful drain is not a distributed shutdown protocol. Each process must
  coordinate its own ingress and local runtime.
- Durable queue ownership, worker leases, and fencing remain authoritative for
  queued work.
- Cancellation during an external tool side effect can leave the outcome
  unknown. Reconcile the effect before retrying; do not blindly replay.
- Synchronous checkpoint/ledger implementations can briefly block the event
  loop. This first async runtime does not claim fully asynchronous persistence.
- Shared providers and tools must be concurrency-safe or isolated per run.
- Keep credentials out of source control. Runtime event logs are metadata-only;
  do not add prompts, tool parameters, tool results, or message bodies.

## Operational signals

The lifecycle exposes `state`, `active`, and `waiting` snapshots. Hosts may
export these as gauges, but keep metric labels low-cardinality (for example,
service and runtime role, not run IDs or user IDs). Admission snapshots are
process-local and should not be summed as if they represented a single
distributed controller.
