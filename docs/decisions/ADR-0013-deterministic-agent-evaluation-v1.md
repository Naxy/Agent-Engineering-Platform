# ADR-0013: Deterministic Agent Evaluation V1

- Status: Proposed
- Date: 2026-11-28
- Scope: Phase 2 · Evaluation System V1

## Context

The platform has deterministic regression checks for context summaries, but
no general-purpose way to evaluate Agent run outputs across repeatable cases.
A common evaluation contract is needed before introducing model-based judges,
datasets, or production quality gates.

## Decision

Add a provider-independent evaluation module with:

1. EvaluationCase for an input and optional exact-output, phrase, and run-budget
   criteria.
2. Evaluator protocol for extensible checks.
3. Built-in exact-output, required/forbidden phrase, and turn/tool-call budget
   evaluators.
4. EvaluationSuite to execute cases sequentially through an injected runner
   and aggregate immutable per-case results.
5. Explicit capture of runner exception types so one failed case does not stop
   the rest of the suite.

The suite evaluates AgentRunResult and does not depend on Agent internals or a
specific model provider. Applications may pass Agent.run_with_result as the
runner.

## Consequences

Positive:
- Deterministic regression checks are repeatable and easy to run in CI.
- Per-check messages make failures explainable.
- Custom evaluators can be added without changing suite orchestration.
- Runner injection supports mock providers and isolated test environments.

Trade-offs and limits:
- Exact and substring checks do not establish semantic correctness or safety.
- Turn/tool-call budgets are not token, latency, or cost measurements.
- V1 runs sequentially in-process and does not persist datasets or reports.
- Runner exception messages are omitted from reports to avoid copying sensitive
  data; only exception types are recorded.
- No LLM-as-a-Judge, embeddings, statistical evaluation, parallel execution,
  retry policy, or dashboard is included.
- Evaluation cases can trigger real side effects if a live Agent runner is
  supplied. Use mock tools and non-production credentials for CI.

## Alternatives considered

- Add evaluation methods directly to Agent: rejected to keep execution and
  evaluation decoupled.
- Use an LLM judge as the first evaluator: rejected because judge outputs add
  nondeterminism and cost before a deterministic baseline exists.
- Adopt a third-party evaluation framework immediately: rejected to keep the
  core contracts small and transparent while requirements are still evolving.
