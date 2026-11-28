# ADR-0007: Provider-independent Context Management

- Status: Accepted
- Date: 2026-11-25

## Context

The Agent currently sends its complete transcript to every provider request. This is simple and preserves tool-call continuity, but long-running runs can exceed a model's context window and increase latency and cost.

## Decision

Introduce an optional, provider-independent `ContextManager` that builds a bounded provider view from the durable transcript.

- System messages are pinned and never silently dropped.
- Recent conversation groups are retained within an input-token budget.
- An assistant tool-call message and its adjacent tool outputs are treated as one atomic group.
- If the pinned system context or newest conversation group cannot fit, raise `ContextBudgetExceeded` instead of silently truncating it.
- Checkpoints continue to store the full transcript. Context selection only affects messages passed to the LLM provider.
- The Agent integration is opt-in to preserve existing behavior for callers that do not configure a manager.
- An optional `ContextSummarizer` compacts only older, complete conversation groups when raw history exceeds the configured budget; recent groups remain verbatim.
- Summary text and an exact covered-message boundary are persisted in `AgentRunState`. The original transcript remains intact, and resume reuses the summary while compacting only newly aged messages.
- Summary content is included as background context rather than system instructions. It is untrusted content and must not be treated as an authorization source.

## Token estimation

The default `ApproximateTokenCounter` is dependency-free and estimates roughly four characters per token plus message overhead. It is a budget guardrail, not an exact tokenizer. Production callers should inject a tokenizer matching the selected model.

The configured `reserve_tokens` is subtracted from `max_tokens` to leave room for output tokens.

## Consequences

Positive:
- Bounded provider input without changing checkpoint recovery semantics.
- No provider-specific dependency.
- Tool-call exchanges are not split by history trimming.
- Deterministic tests can use an injected counter.

Limitations:
- No built-in LLM summarizer, summarization prompt, retry policy, or model selection; callers inject a `ContextSummarizer`.
- No semantic retrieval or long-term memory.
- No automatic model tokenizer discovery.
- A single oversized newest group fails explicitly even when compaction is enabled.
- Summary quality and prompt-injection resistance depend on the injected summarizer and application policy.
