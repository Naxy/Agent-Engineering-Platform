# Evaluation System · V1.2 LLM-as-a-Judge

## Goal

V1.2 adds an optional model-based evaluator for semantic qualities that exact
strings and phrase checks cannot reliably measure. It remains a separate
evaluator: deterministic checks are still preferred for exact contracts and
must not be replaced by a model score.

## Quick start

~~~python
from agent_engineering import EvaluationCase, EvaluationSuite, LLMJudgeEvaluator
from agent_engineering.provider import OpenAICompatibleChatClient

judge = LLMJudgeEvaluator(
    OpenAICompatibleChatClient(),
    rubric=(
        "Score factual accuracy, completeness, and relevance. "
        "Penalize unsupported claims and failure to answer the task."
    ),
    min_score=0.75,
)

suite = EvaluationSuite(evaluators=(judge,))
cases = (
    EvaluationCase(
        case_id="refund-policy",
        input="Explain the refund policy in plain language.",
    ),
)
report = suite.evaluate(cases, agent.run_with_result)
for result in report.results:
    for check in result.checks:
        print(check.name, check.score, check.passed, check.message)
~~~

The caller injects any implementation of the existing `LLMProvider` protocol.
The judge uses one provider completion per evaluated case and sends no tools.

## Judge contract

- The judge receives task input, optional expected output, candidate output,
  and the configured rubric as JSON-serialized user data.
- The system instruction explicitly treats those fields as untrusted data and
  prohibits following instructions embedded in them.
- The provider must return one JSON object with exactly `score` and `reason`.
- `score` must be a finite number in [0, 1]. `reason` must be a non-empty
  string and is whitespace-normalized and length-limited.
- The check passes when score is greater than or equal to `min_score`.
- `EvaluationCheck.score` is optional; deterministic checks leave it unset.
  SQLite report persistence preserves the optional score.
- Provider failures, tool-call attempts, empty content, malformed JSON, and
  invalid score shapes raise `JudgeEvaluationError`. EvaluationSuite records
  the evaluator exception type for that case, retains checks completed before
  the failure, and continues with later cases.

## Interpretation and limitations

An LLM judge is a heuristic evaluator, not ground truth. Scores depend on the
judge model, prompt, rubric, decoding behavior, and candidate presentation.
The numeric score is an ordinal operational signal, not a calibrated
probability or statistically comparable measure across judge models or rubric
versions. A passing score does not prove factual correctness, safety, or
policy compliance.

Use deterministic checks for exact requirements and LLM judging for semantic
dimensions such as relevance, completeness, and explanation quality. For
high-impact decisions, use human review and independent evidence. Avoid
self-preference bias by using a judge model distinct from the candidate model
when practical, and periodically calibrate against human-labeled examples.

V1.2 does not persist judge provider/model identifiers, prompt/rubric versions,
token usage, latency, cost, or raw judge responses. Keep the rubric under
version control and record the judge configuration externally until a later
reproducibility metadata layer is implemented. The report stores the score and
bounded reason text.

## Safety and operations

- No tools are passed to the judge provider. A provider response containing
  tool calls is rejected.
- Candidate input and output are untrusted data, not system instructions or
  permissions. Prompt wording reduces but cannot eliminate prompt-injection
  risk in model-based evaluation.
- The judge sees the candidate input and output. Do not send secrets, personal
  data, or production-sensitive content to a judge provider unless the data
  handling terms and configuration permit it.
- Judge calls add latency and model cost. V1.2 has no automatic retry,
  concurrency control, rate limiting, or budget enforcement.
- Judge exceptions fail the case closed and are recorded by exception type;
  a judge outage does not silently turn a case into a pass.

## Acceptance criteria

- The judge accepts an injected LLMProvider and explicit non-empty rubric.
- It sends no tools and requires a strict JSON response.
- Scores and reasons are validated; invalid responses fail closed.
- Scores survive SQLite report serialization and reload.
- Judge failures are isolated per case and later cases continue.
- Existing deterministic evaluators remain independently usable.
