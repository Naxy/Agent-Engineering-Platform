# Context Management · V1.1

## Goal

Build a bounded, provider-independent context view while preserving the complete durable run transcript.

## Included in this increment

1. Pin system instructions.
2. Reserve a configurable output-token allowance.
3. Retain the newest conversation groups within the input budget.
4. Keep assistant tool-call messages and their adjacent tool outputs together.
5. Fail explicitly if pinned instructions or the newest group cannot fit.
6. Keep the full transcript in CheckpointStore; trim only the provider request view.
7. Allow injection of a model-specific TokenCounter.
8. Expose deterministic selection diagnostics: total/retained/dropped message counts and retained conversation-group count.
9. Emit a privacy-conscious `context.built` Agent event with estimated tokens, budget, and retained/dropped message counts.

## Reliability guarantees

Context construction validates tool exchanges before selecting history:

- Every assistant tool call must have exactly one adjacent result for each requested tool-call ID.
- Orphaned tool results are rejected.
- Missing, unexpected, or duplicate tool results are rejected.
- A malformed transcript raises `InvalidContextHistory`; it is never silently rewritten or sent to the provider.

A RUNNING checkpoint may temporarily contain an incomplete tool exchange after a process crash. The Agent resume path is responsible for completing pending tool executions before building the next provider request. ContextManager itself remains a pure, non-mutating projection.

## Not included yet

- LLM-based summarization or compaction
- Vector/keyword retrieval and external memory
- Multi-agent context isolation
- Automatic tokenizer/model discovery
- Per-message retention policies and sensitive-data redaction

## API

```python
from agent_engineering.context import ContextManager

manager = ContextManager(max_tokens=16_000, reserve_tokens=2_000)
agent = Agent(
    provider=provider,
    tools=tools,
    context_manager=manager,
)
```

The default estimator is approximate. For production use, inject a TokenCounter implemented with the target model's tokenizer. The existing `TokenCounter` Protocol is the adapter boundary: implement `count(messages)` using the target model's tokenizer and pass that implementation to `ContextManager`. `max_tokens` is the total context budget and `reserve_tokens` is withheld for model output.

When an Agent has an event handler and a ContextManager, each provider request emits `AgentEventType.CONTEXT_BUILT`. The event reports estimated tokens, configured budget, retained messages, and dropped messages. It deliberately excludes message text, user input, tool arguments, and tool outputs. These values are estimates/selection diagnostics, not provider-reported token usage.

## Acceptance criteria

- System messages remain present.
- The newest complete conversation groups are retained in chronological order.
- Tool-call exchanges are not split by context selection.
- Malformed or incomplete tool exchanges fail explicitly.
- Selected input stays within the configured budget.
- Oversized pinned/newest content fails explicitly.
- Checkpoint history remains complete after a resumed run sends a trimmed provider view.
- Context selection diagnostics match the built provider view.
- Agent emits context metrics without including transcript content.
