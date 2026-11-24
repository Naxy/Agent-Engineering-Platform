# ADR-0002: Agent Run State and Checkpoint Store

- Status: Accepted for the Phase 1 runtime prototype
- Date: 2026-11-23

## Context

The Agent loop currently keeps its conversation messages only in local process memory. A process restart loses the run context. The next runtime increment needs a provider-neutral state representation and a storage boundary without committing the project to a database server or task queue.

## Decision

1. Represent a run snapshot as an immutable `AgentRunState`: run ID, lifecycle status, normalized messages, turn/tool counters, optional final output, timestamps, and optimistic version.
2. Define a small `CheckpointStore` Protocol with `save` and `load`.
3. Provide an in-memory implementation for tests and a SQLite implementation using the Python standard library.
4. Use optimistic version checks. A writer must save against the version it previously loaded; stale writes fail with `CheckpointConflict`.
5. Serialize normalized provider-independent messages plus an optional, JSON-serializable, versioned `provider_state` extension. Providers may expose `export_state()` / `import_state(state)`; the Agent captures exported state at each checkpoint. This extension is provider-specific and is not a claim of cross-provider portability.

## Recovery semantics and limitations

- The state and persistence primitives are wired into Agent execution boundaries for automatic checkpointing. A public Agent resume API is not implemented yet.
- A checkpoint taken around a side-effecting tool cannot guarantee exactly-once execution. A crash after the side effect but before recording its result may cause the tool to execute again after recovery.
- The intended initial delivery guarantee is at-least-once. Side-effecting tools should be idempotent or accept an idempotency key before automatic retry is enabled.
- `OpenAIResponsesClient` now exports/imports its raw output-item cache using provider-state schema version 1, and Agent checkpoints persist that state. The public resume API is still pending; callers must not yet assume a RUNNING checkpoint can be resumed safely.
- SQLite is a local single-node persistence option, not a distributed coordination or high-availability store.

## Consequences

The storage contract is testable independently and can be replaced by a durable backend later. The next increment must integrate save points into Agent transitions, define resume behavior, and test crash windows before describing the Runtime as recoverable.
