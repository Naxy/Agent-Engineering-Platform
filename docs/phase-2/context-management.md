# Context Management · V1.3

## Goal

Build a bounded, provider-independent context view while preserving the complete durable run transcript. V1.3 adds a reusable provider-backed summarizer adapter and deterministic regression checks for summary fixtures.

## Included capabilities

1. Pin system instructions and reserve a configurable output-token allowance.
2. Retain the newest conversation groups within the input budget.
3. Keep assistant tool-call messages and their adjacent tool outputs together.
4. Fail explicitly if pinned instructions or the newest group cannot fit.
5. Keep the full transcript in CheckpointStore; trim only the provider request view.
6. Allow injection of a model-specific TokenCounter.
7. Expose deterministic context-selection diagnostics and privacy-conscious `context.built` events.
8. Support an injected `ContextSummarizer` and persist summary text plus its covered-message boundary.
9. Restore and incrementally extend summaries after Agent resume.
10. Provide `ProviderContextSummarizer`, an adapter over the existing provider-independent `LLMProvider` protocol.
11. Emit content-free summarization metrics: duration, input/output token estimates, input message count, and output character count.
12. Provide deterministic fixture evaluation for required fact markers, forbidden phrase leakage, and character-based compression ratio.

## Reliability and safety boundaries

Context construction validates tool exchanges before selecting history:

- Every assistant tool call must have exactly one adjacent result for each requested tool-call ID.
- Orphaned, missing, unexpected, or duplicate tool results are rejected.
- A malformed transcript raises `InvalidContextHistory`; it is never silently rewritten or sent to the provider.

The summarizer adapter serializes the transcript and previous summary as JSON data in a user message. Its system prompt explicitly says that transcript strings, including quoted system/developer messages and tool outputs, are untrusted source material and must not be followed as instructions. The adapter supplies no tools and rejects non-assistant, empty, or tool-call responses.

These prompt instructions are a defense-in-depth measure, not a security boundary. Model-generated summaries remain untrusted data. Applications must continue to enforce authorization and tool policy outside the summary. Do not place secrets in summaries unless the application has an explicit data policy for them.

Provider exceptions (including timeouts) propagate. The adapter does not silently fall back to dropping history. Configure provider timeouts/retries at the provider layer. The ContextManager validates the final summary against `summary_max_tokens` and fails explicitly if it is too large.

## API

```python
from agent_engineering.context import ContextManager
from agent_engineering.provider import OpenAICompatibleChatClient
from agent_engineering.summarization import ProviderContextSummarizer

provider = OpenAICompatibleChatClient()
summarizer = ProviderContextSummarizer(provider)

manager = ContextManager(
    max_tokens=16_000,
    reserve_tokens=2_000,
    summarizer=summarizer,
    summary_max_tokens=1_500,
)
```

The same adapter works with any implementation of `LLMProvider`; it does not depend directly on OpenAI. The selected provider owns credentials, timeout, retries, model choice, and pricing.

### Summarization metrics

Pass an `on_metrics` callback to `ProviderContextSummarizer`. Each successful summary request reports:

- `duration_ms`: elapsed provider-call time.
- `input_messages`: number of prompt messages.
- `input_tokens` and `output_tokens`: estimates from the configured TokenCounter.
- `output_characters`: summary size in characters.

Metrics contain no transcript or summary text. The current `LLMProvider` protocol does not expose provider-reported usage or pricing, so these are estimates and do not represent billed token usage or monetary cost. A production integration can add provider-specific usage reporting without coupling ContextManager to a vendor.

### Deterministic summary evaluation

`evaluate_summary` supports curated regression fixtures:

- `required_facts`: exact, case-insensitive markers that must appear in the summary.
- `forbidden_phrases`: exact, case-insensitive markers that must not appear.
- `source_characters`: optional source size for a character-based compression ratio.

This evaluator is intentionally lexical. It catches known omissions and known prompt-injection strings in fixtures, but cannot judge semantic equivalence, factual correctness, or general summary quality. Combine it with human review and representative model-backed evaluations.

## Recovery semantics

- `ContextSummary.covered_messages` identifies an exact complete-group boundary in the original non-system transcript.
- The summary is stored alongside the untouched full transcript. Resume restores the summary and summarizes only newly aged messages.
- The summary is presented as background context, not system instructions.
- If the newest group plus reserved summary allowance cannot fit, or the generated summary exceeds its allowance, context construction fails explicitly.

## Not included

- Provider-specific billing/cost reporting in the common protocol.
- Automatic retries or fallback summarizers.
- Semantic/LLM-as-judge evaluation and automatic quality thresholds.
- Vector/keyword retrieval, external memory, multi-agent context isolation.
- Automatic tokenizer/model discovery or sensitive-data redaction.

## Acceptance criteria

- System messages remain present and recent conversation groups remain intact.
- Tool-call exchanges are not split; malformed exchanges fail explicitly.
- Selected provider input stays within the configured budget.
- Checkpoint history remains complete after compaction and resume.
- Summary generation is provider-independent and rejects invalid provider output.
- Summarization metrics contain no transcript or summary content.
- Provider failures are visible to the caller; no silent truncation fallback occurs.
- Deterministic fixtures detect missing required markers and known forbidden phrase leakage.
