# Context Management · V1.2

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
9. Emit a privacy-conscious `context.built` Agent event with estimated tokens, budget, retained/dropped message counts, and compacted message count.
10. Support an injected `ContextSummarizer` that summarizes older complete conversation groups when the raw history no longer fits.
11. Persist summary text and its covered-message boundary in `AgentRunState`; restore and incrementally extend it after resume.
12. Preserve the full original transcript in checkpoints; compaction changes only the provider view and summary metadata.

## Reliability guarantees

Context construction validates tool exchanges before selecting history:

- Every assistant tool call must have exactly one adjacent result for each requested tool-call ID.
- Orphaned tool results are rejected.
- Missing, unexpected, or duplicate tool results are rejected.
- A malformed transcript raises `InvalidContextHistory`; it is never silently rewritten or sent to the provider.

A RUNNING checkpoint may temporarily contain an incomplete tool exchange after a process crash. The Agent resume path is responsible for completing pending tool executions before building the next provider request. ContextManager itself remains a pure, non-mutating projection.

## Not included yet

- Built-in LLM summarizer/provider integration; callers supply a `ContextSummarizer` implementation.
- Vector/keyword retrieval and external memory
- Multi-agent context isolation
- Automatic tokenizer/model discovery
- Per-message retention policies and sensitive-data redaction

## API

```python
from agent_engineering.context import ContextManager

manager = ContextManager(max_tokens=16_000, reserve_tokens=2_000)

# Optional: inject a model-backed or deterministic summarizer.
manager = ContextManager(
    max_tokens=16_000,
    reserve_tokens=2_000,
    summarizer=my_summarizer,
    summary_max_tokens=1_500,
)
agent = Agent(
    provider=provider,
    tools=tools,
    context_manager=manager,
)
```

The default estimator is approximate. For production use, inject a TokenCounter implemented with the target model's tokenizer. The existing `TokenCounter` Protocol is the adapter boundary: implement `count(messages)` using the target model's tokenizer and pass that implementation to `ContextManager`. `max_tokens` is the total context budget and `reserve_tokens` is withheld for model output.

When an Agent has an event handler and a ContextManager, each provider request emits `AgentEventType.CONTEXT_BUILT`. The event reports estimated tokens, configured budget, provider-view message count, omitted raw-transcript message count, and the cumulative number of messages represented by a newly generated summary. The provider-view count includes the synthetic summary message when present. Events deliberately exclude message text, summary text, user input, tool arguments, and tool outputs. These values are estimates/selection diagnostics, not provider-reported token usage.

### Compaction and recovery

- Compaction is opt-in. Configure both a `ContextSummarizer` and `summary_max_tokens`; without them, V1 recent-history trimming behavior is unchanged.
- The manager reserves the configured summary allowance, keeps the newest complete groups verbatim, and asks the summarizer to compress only the older prefix.
- The summarizer receives the newly compacted messages and, when present, the previous summary. Its output must be non-empty and fit the summary allowance.
- `ContextSummary.covered_messages` identifies an exact complete-group boundary in the original non-system transcript. A malformed boundary is rejected.
- The summary is stored in the checkpoint alongside the untouched full transcript. Resume restores the summary and only summarizes newly aged messages, avoiding repeated summarization of already-covered history.
- The summary is presented to the model as background context, not as system instructions. It is still untrusted model-generated content; applications must choose a summarizer and prompt policy appropriate to their data sensitivity.
- If the newest group plus the reserved summary allowance cannot fit, or the generated summary exceeds its allowance, context construction fails explicitly rather than discarding recent content.
- A custom summarizer may call an LLM, but provider selection, prompt design, retries, timeouts, token pricing, and quality evaluation remain the integration's responsibility in this increment.

## Acceptance criteria

- System messages remain present.
- The newest complete conversation groups are retained in chronological order.
- Tool-call exchanges are not split by context selection.
- Malformed or incomplete tool exchanges fail explicitly.
- Selected input stays within the configured budget.
- Oversized pinned/newest content fails explicitly.
- Checkpoint history remains complete after a resumed run sends a trimmed provider view.
- Context selection diagnostics match the built provider view.
- Agent emits context metrics without including transcript or summary content.
- Compaction summarizes only complete older groups and preserves the newest groups verbatim.
- Checkpoint round trips preserve summary text and its covered-message boundary.
- Resume reuses the stored summary and extends it without deleting original transcript messages.
- Summary overflow and invalid summary boundaries fail explicitly.
