# Agent Loop Runtime Control

The synchronous Agent API accepts an optional `RunControl`:

```python
from agent_engineering import CancellationToken, RunControl, RunDeadline

token = CancellationToken()
control = RunControl(cancellation=token, deadline=RunDeadline.after(30))

result = agent.run_with_result("Process this request", run_control=control)
```

The same optional keyword is available on `Agent.run`. Existing callers remain compatible.

## Safe-point behavior

The Agent checks the control before starting another model request and before starting each tool call. It checks again before committing a successful terminal state.

If a synchronous provider or tool is already executing, cancellation does not interrupt it. When a tool returns, its result is checkpointed before the next cancellation check. This preserves evidence of a completed side effect and avoids discarding the tool result merely because cancellation arrived while the tool was running.

## Checkpoint semantics

A cooperative cancellation raises `RunCancelledError`. The Agent does not convert that exception into a FAILED checkpoint and does not mark the run COMPLETED. The latest durable checkpoint remains RUNNING, allowing an explicit later resume. Cancellation itself is process-local in this iteration; it is not persisted as a durable cancellation request and does not automatically prevent a later resume.

A provider response is checkpointed before a subsequent safe-point check. This allows a later resume to continue from the recorded assistant response rather than needlessly repeating the provider request.

## Limitations

- This is cooperative cancellation, not forceful interruption.
- A blocking synchronous provider or tool may continue until it returns.
- The cancellation token and monotonic deadline are process-local and are not serialized into checkpoints.
- A cancelled run remains RUNNING; durable terminal cancellation state and cancellation propagation across process restarts are future work.
- Existing worker fencing/run guards remain separate and continue to protect durable ownership.


## Resume behavior

`Agent.resume` accepts the same optional `run_control` keyword as `Agent.run` and `Agent.run_with_result`. The existing `run_guard` remains independent and continues to enforce worker ownership/fencing.

Resume checks cancellation/deadline before beginning recovery work, before replaying each pending tool, before starting model requests, and before committing a completed terminal state. If cancellation is requested while a replayed tool is running, the tool result is checkpointed first; cancellation is then observed at the next safe point. The checkpoint remains RUNNING and can be explicitly resumed again with a fresh control.

Cancellation and deadline state are still process-local. They are not restored from the checkpoint, and this change does not add durable cancellation state.
