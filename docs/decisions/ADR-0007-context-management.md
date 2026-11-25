# ADR-0007: Provider-independent Context Management

- Status: Proposed for Phase 2 implementation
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

## Token estimation

The default `ApproximateTokenCounter` is dependency-free and estimates roughly four UTF-8 characters per token plus message overhead. It is a budget guardrail, not an exact tokenizer. Production callers should inject a tokenizer matching the selected model.

The configured `reserve_tokens` is subtracted from `max_tokens` to leave room for output tokens.

## Consequences

Positive:
- Bounded provider input without changing checkpoint recovery semantics.
- No provider-specific dependency.
- Tool-call exchanges are not split by history trimming.
- Deterministic tests can use an injected counter.

Limitations:
- No summarization, semantic retrieval, or long-term memory in this increment.
- No automatic model tokenizer discovery.
- A single oversized newest turn fails explicitly and requires a later summarization/retrieval strategy.
