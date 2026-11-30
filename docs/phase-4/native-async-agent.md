# Native Async Agent

\`AsyncAgent\` is a separate execution loop built on \`AsyncLLMProvider\` and
\`AsyncToolRegistry\`. It awaits provider and tool calls directly; it does not call
the synchronous \`Agent\` and does not use \`asyncio.to_thread()\`.

## Basic usage

\`\`\`python
import asyncio

from agent_engineering import (
    AsyncAgent,
    AsyncFunctionTool,
    AsyncToolRegistry,
    Message,
)


class DemoProvider:
    async def complete(self, messages, tools=()):
        return Message(role="assistant", content="completed asynchronously")


async def main() -> None:
    registry = AsyncToolRegistry()
    registry.register(
        AsyncFunctionTool(
            name="lookup",
            description="Look up an item",
            parameters={
                "type": "object",
                "properties": {"item_id": {"type": "string"}},
                "required": ["item_id"],
                "additionalProperties": False,
            },
            handler=lookup_item,  # an async callable
        )
    )
    agent = AsyncAgent(provider=DemoProvider(), tools=registry)
    result = await agent.run_with_result("Please look up item 123")
    print(result.output)


asyncio.run(main())
\`\`\`

The provider must implement \`async complete(messages, tools=()) -> Message\`.
Tool handlers and optional context handlers must be genuine async callables.
Synchronous handlers are rejected when registered.

## Persistence and recovery

\`AsyncAgent\` can reuse the existing \`CheckpointStore\` and \`ExecutionLedger\`
contracts. \`InMemoryCheckpointStore\` and \`InMemoryExecutionLedger\` are suitable
for tests and single-process experiments; use the SQLite implementations when
restart durability is required.

A tool call is recorded as \`RUNNING\` before its handler is awaited. On normal
completion, the serialized result is committed to the ledger before its tool
message is written to the checkpoint. If a process fails between those writes,
resume replays the ledger's successful result without invoking the tool again.

If \`asyncio.Task.cancel()\` interrupts a tool handler, its ledger entry remains
\`RUNNING\`. Resume raises \`ToolOutcomeUnknown\`; it does not blindly repeat a
possibly completed external side effect. Reconcile that side effect before
taking any manual recovery action. A tool should still honor the supplied
idempotency key or provide an external reconciliation mechanism.

\`initialize_run()\` creates a durable initial checkpoint. \`resume(run_id)\` only
accepts a \`RUNNING\` checkpoint. Cancellation and deadlines supplied through
\`RunControl\` are cooperative safe-point checks and are distinct from
\`asyncio.Task.cancel()\`.

## Explicit first-version limitations

- Checkpoint and ledger interfaces are synchronous. SQLite calls can briefly
  block the event loop; this implementation does not claim fully non-blocking
  persistence.
- Context compaction is not integrated. The current \`ContextManager\` and
  provider-backed summarizer are synchronous; AsyncAgent does not invoke them
  from the event loop.
- The \`AsyncLLMProvider\` contract has no standard timeout parameter. Provider
  request timeouts remain the concrete provider's responsibility. A
  \`RunDeadline\` is checked at safe points but cannot forcibly interrupt an
  in-flight provider or tool coroutine.
- \`asyncio.Task.cancel()\` is delivered to the currently awaited coroutine. If
  it interrupts a tool, the external outcome may be unknown even though the
  coroutine was cancelled.
- The event handler is a synchronous, best-effort callback. Keep it fast; a
  blocking callback can block the event loop.
- The first version does not add native async OpenTelemetry exporters,
  admission control, or graceful-shutdown orchestration.

## Compatibility

The synchronous \`Agent\`, \`LLMProvider\`, and \`ToolRegistry\` APIs are unchanged.
Use \`AsyncAgent\` only with the native async provider and tool contracts.
