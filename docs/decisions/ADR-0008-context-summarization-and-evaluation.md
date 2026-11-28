# ADR-0008: Provider-backed Context Summarization and Evaluation

- Status: Accepted
- Date: 2026-11-28

## Context

Context Management V1.2 introduced a provider-independent `ContextSummarizer` protocol and durable summary persistence, but left model invocation, prompt safety, and summary regression checks to each application. Reimplementing these concerns in every integration would create inconsistent safety and observability behavior.

## Decision

1. Implement `ProviderContextSummarizer` as an adapter over the existing `LLMProvider` protocol. ContextManager remains provider-independent.
2. Send the transcript and previous summary as JSON-serialized user data. The summarizer system prompt treats all transcript strings as untrusted source material and explicitly forbids following embedded instructions.
3. Do not expose tools to the summarization request. Reject responses that are not assistant text, contain tool calls, or are empty.
4. Propagate provider failures. Do not silently fall back to dropping old context.
5. Emit content-free timing and token-estimate metrics through an optional callback. The common provider protocol currently has no provider-reported usage or pricing contract.
6. Add a deterministic fixture evaluator for required fact markers, forbidden phrase leakage, and character-based compression ratio. Document that lexical checks are not semantic evaluation.

## Consequences

### Positive

- Applications can reuse one provider-independent summarizer adapter.
- Prompt-injection handling is explicit and testable at the adapter boundary.
- Provider errors are visible, and no hidden history-loss fallback is introduced.
- Summary latency and approximate token usage can be observed without logging conversation content.
- Curated regression fixtures can detect known omissions and known unsafe phrase leakage.

### Trade-offs and limitations

- Prompt instructions do not create a security boundary; summaries remain untrusted model output.
- Lexical fixture evaluation cannot prove semantic fidelity or detect all hallucinations.
- Token counts are estimates unless a model-specific TokenCounter is injected.
- Cost cannot be calculated until providers expose usage and pricing metadata.
- Timeout, retry, provider choice, and data-retention policy remain application/provider responsibilities.
