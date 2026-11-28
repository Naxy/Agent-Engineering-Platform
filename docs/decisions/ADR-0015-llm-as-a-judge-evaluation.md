# ADR-0015: Optional LLM-as-a-Judge Evaluation

- Status: Proposed
- Date: 2026-11-29
- Scope: Phase 2 · Evaluation System V1.2

## Context

Deterministic evaluation covers exact outputs, text markers, and runtime
budgets. It cannot adequately measure semantic qualities such as relevance,
completeness, or explanation quality. Adding a model judge can help, but its
subjectivity and operational risks must remain explicit.

## Decision

Add an optional `LLMJudgeEvaluator` implementing the existing Evaluator
protocol. It receives an injected `LLMProvider`, an explicit rubric, and a
minimum passing score.

1. Each case is evaluated with one provider completion and no tools.
2. Task input, optional expected output, candidate output, and rubric are
   JSON-serialized as untrusted user data.
3. The judge must return exactly a JSON object containing a finite score in
   [0, 1] and a non-empty reason.
4. Passing is determined by the configured score threshold.
5. EvaluationCheck gains an optional score field; deterministic checks leave
   it unset, and SQLite report persistence round-trips it.
6. Judge failures are recorded by exception type at the case level. Previously
   completed checks are retained and later cases continue.

## Consequences

Positive:
- Semantic evaluation can coexist with deterministic acceptance checks.
- The judge is provider-independent and can use any existing LLMProvider.
- Strict response validation and no-tool invocation make failures explicit.
- Evaluation reports can retain judge scores alongside deterministic checks.

Trade-offs and limits:
- A model score is a heuristic, not ground truth or a calibrated probability.
- Scores are not comparable across different judge models or rubric versions
  without calibration.
- Judge model, prompt/rubric version, token usage, latency, and cost are not
  persisted in this version.
- Prompt-injection risk cannot be fully eliminated; candidate data remains
  untrusted.
- Calls add cost and latency. No retry, concurrency, rate limit, or budget
  control is introduced.
- Human review remains necessary for high-impact decisions.

## Alternatives considered

- Replace deterministic checks with a judge: rejected because exact contracts
  are cheaper, more reproducible, and less ambiguous.
- Hardcode one provider: rejected to preserve the existing LLMProvider
  abstraction.
- Treat score as confidence/probability: rejected because no calibration
  process exists.
- Add judge metadata and calibration datasets now: deferred to the later
  reproducibility and evaluation-baseline work.
