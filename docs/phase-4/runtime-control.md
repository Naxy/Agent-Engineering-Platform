# Runtime Control Primitives

The first Phase 4 implementation slice adds process-local cooperative controls:

- `CancellationToken`: a thread-safe, one-way cancellation signal. The first cancellation reason wins.
- `RunDeadline`: a finite deadline based on a monotonic clock, with a remaining-budget view.
- `RunControl`: a single safe-point check that observes cancellation before deadline expiry.

Example:

```python
from agent_engineering.runtime_control import (
    CancellationToken,
    RunControl,
    RunDeadline,
)

cancellation = CancellationToken()
control = RunControl(
    cancellation=cancellation,
    deadline=RunDeadline.after(30.0),
)

# Call at safe points before starting another provider/tool operation
# or committing a state transition.
control.check()

# May be called by a shutdown handler or another thread:
cancellation.cancel("application is shutting down")
```

## Semantics and limitations

- Cancellation is cooperative. A run observes it when it calls `RunControl.check()`.
- A check does not interrupt an in-flight synchronous provider request or tool function.
- Python threads cannot be safely force-killed; hard execution limits need a process/container isolation boundary.
- Deadlines use monotonic time and are process-local. They are not serialized into checkpoints and cannot be resumed across process restarts yet.
- This slice defines primitives only. Agent-loop integration and durable cancellation state transitions are separate work and must define how cancellation is represented without marking a run as completed.
- Cancellation takes precedence when both cancellation and deadline expiry are observed at the same safe point.
