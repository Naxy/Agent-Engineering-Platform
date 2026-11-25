# Context Management · V1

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

The default estimator is approximate. For production use, inject a TokenCounter implemented with the target model's tokenizer. `max_tokens` is the total context budget and `reserve_tokens` is withheld for model output.

## Acceptance criteria

- System messages remain present.
- The newest complete conversation groups are retained in chronological order.
- Tool-call exchanges are not split by context selection.
- Selected input stays within the configured budget.
- Oversized pinned/newest content fails explicitly.
- Checkpoint history remains complete after a resumed run sends a trimmed provider view.
