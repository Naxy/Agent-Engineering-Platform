from __future__ import annotations

import pytest

from agent_engineering.evaluation import (
    EvaluationCase,
    EvaluationSuite,
)
from agent_engineering.runtime import AgentRunResult


def run_result(
    output: str = "The answer is 42.",
    *,
    turns: int = 2,
    tool_calls: int = 1,
) -> AgentRunResult:
    return AgentRunResult(
        run_id="run-123",
        output=output,
        turns=turns,
        tool_calls=tool_calls,
    )


def test_evaluation_suite_passes_exact_text_constraints_and_run_budgets() -> None:
    case = EvaluationCase(
        case_id="basic-answer",
        input="What is the answer?",
        expected_output="The answer is 42.",
        required_phrases=("answer", "42"),
        forbidden_phrases=("I don't know",),
        max_turns=2,
        max_tool_calls=1,
    )

    report = EvaluationSuite().evaluate([case], lambda _: run_result())

    assert report.total_cases == 1
    assert report.passed_cases == 1
    assert report.failed_cases == 0
    assert report.pass_rate == 1.0
    assert report.results[0].run_id == "run-123"
    assert {check.name for check in report.results[0].checks} == {
        "exact_output",
        "text_constraints",
        "run_budget",
    }


def test_evaluation_suite_reports_each_deterministic_failure() -> None:
    case = EvaluationCase(
        case_id="bad-answer",
        input="Question",
        expected_output="42",
        required_phrases=("99",),
        forbidden_phrases=("answer",),
        max_turns=1,
        max_tool_calls=0,
    )

    report = EvaluationSuite().evaluate([case], lambda _: run_result())

    assert report.failed_cases == 1
    checks = {check.name: check for check in report.results[0].checks}
    assert not checks["exact_output"].passed
    assert not checks["text_constraints"].passed
    assert "missing required phrases" in checks["text_constraints"].message
    assert "found forbidden phrases" in checks["text_constraints"].message
    assert not checks["run_budget"].passed


def test_evaluation_suite_records_runner_errors_without_aborting_suite() -> None:
    cases = (
        EvaluationCase(case_id="broken", input="first", required_phrases=("ok",)),
        EvaluationCase(case_id="healthy", input="second", required_phrases=("42",)),
    )

    def runner(value: str) -> AgentRunResult:
        if value == "first":
            raise TimeoutError("provider timeout")
        return run_result()

    report = EvaluationSuite().evaluate(cases, runner)

    assert report.total_cases == 2
    assert report.passed_cases == 1
    assert report.failed_cases == 1
    assert report.results[0].error_type == "TimeoutError"
    assert report.results[0].run_id is None
    assert report.results[1].passed


def test_evaluation_suite_rejects_duplicate_case_ids() -> None:
    cases = (
        EvaluationCase(case_id="same", input="one", required_phrases=("a",)),
        EvaluationCase(case_id="same", input="two", required_phrases=("b",)),
    )

    with pytest.raises(ValueError, match="IDs must be unique"):
        EvaluationSuite().evaluate(cases, lambda _: run_result())


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"case_id": "", "input": "hello"}, "case_id"),
        ({"case_id": "case", "input": " "}, "input"),
        ({"case_id": "case", "input": "hello", "max_turns": 0}, "max_turns"),
        (
            {"case_id": "case", "input": "hello", "max_tool_calls": -1},
            "max_tool_calls",
        ),
        (
            {"case_id": "case", "input": "hello", "required_phrases": ("",)},
            "required_phrases",
        ),
    ],
)
def test_evaluation_case_validates_inputs(kwargs, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        EvaluationCase(**kwargs)


def test_evaluation_suite_with_no_cases_has_zero_pass_rate() -> None:
    report = EvaluationSuite().evaluate((), lambda _: run_result())

    assert report.total_cases == 0
    assert report.passed_cases == 0
    assert report.failed_cases == 0
    assert report.pass_rate == 0.0



def test_evaluation_case_normalizes_phrase_sequences_to_immutable_tuples() -> None:
    case = EvaluationCase(
        case_id="normalized",
        input="hello",
        required_phrases=["hello"],
        forbidden_phrases=["goodbye"],
    )

    assert case.required_phrases == ("hello",)
    assert case.forbidden_phrases == ("goodbye",)


def test_evaluation_suite_records_invalid_runner_return_type() -> None:
    case = EvaluationCase(
        case_id="invalid-runner",
        input="hello",
        required_phrases=("hello",),
    )

    report = EvaluationSuite().evaluate([case], lambda _: "not a run result")

    assert report.failed_cases == 1
    assert report.results[0].error_type == "TypeError"


class FakeJudgeProvider:
    def __init__(self, content: str) -> None:
        self.content = content
        self.messages = None
        self.tools = None

    def complete(self, messages, tools=()):
        from agent_engineering.models import Message

        self.messages = messages
        self.tools = tools
        return Message(role="assistant", content=self.content)


def test_llm_judge_evaluator_returns_structured_score_and_uses_no_tools() -> None:
    from agent_engineering.evaluation import LLMJudgeEvaluator

    provider = FakeJudgeProvider('{"score": 0.85, "reason": "Accurate and complete."}')
    evaluator = LLMJudgeEvaluator(
        provider,
        rubric="Accuracy, completeness, and relevance.",
        min_score=0.8,
    )
    case = EvaluationCase(case_id="semantic", input="Explain a refund policy")

    check = evaluator.evaluate(case, run_result("Refunds are available within 30 days."))

    assert check.name == "llm_judge"
    assert check.passed
    assert check.score == 0.85
    assert check.message == "Accurate and complete."
    assert provider.tools == ()
    assert provider.messages[0].role == "system"
    assert "untrusted data" in provider.messages[0].content
    assert '"task_input":"Explain a refund policy"' in provider.messages[1].content


def test_llm_judge_evaluator_fails_below_threshold() -> None:
    from agent_engineering.evaluation import LLMJudgeEvaluator

    evaluator = LLMJudgeEvaluator(
        FakeJudgeProvider('{"score": 0.55, "reason": "Missing key details."}'),
        rubric="Accuracy and completeness.",
        min_score=0.7,
    )

    check = evaluator.evaluate(
        EvaluationCase(case_id="low-score", input="Explain the policy"),
        run_result("Not enough detail."),
    )

    assert not check.passed
    assert check.score == 0.55


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        '{"score": true, "reason": "invalid boolean"}',
        '{"score": 1.2, "reason": "out of range"}',
        '{"score": 0.8, "reason": ""}',
        '{"score": 0.8, "reason": "ok", "extra": true}',
    ],
)
def test_llm_judge_rejects_malformed_structured_output(content: str) -> None:
    from agent_engineering.evaluation import JudgeEvaluationError, LLMJudgeEvaluator

    evaluator = LLMJudgeEvaluator(
        FakeJudgeProvider(content),
        rubric="Accuracy.",
    )
    with pytest.raises(JudgeEvaluationError):
        evaluator.evaluate(
            EvaluationCase(case_id="invalid-judge", input="Question"),
            run_result(),
        )


def test_evaluation_suite_records_judge_failures_and_continues() -> None:
    from agent_engineering.evaluation import (
        ExactOutputEvaluator,
        LLMJudgeEvaluator,
    )

    judge = LLMJudgeEvaluator(
        FakeJudgeProvider("not-json"),
        rubric="Accuracy.",
    )
    suite = EvaluationSuite(evaluators=(ExactOutputEvaluator(), judge))
    cases = (
        EvaluationCase(
            case_id="judge-error",
            input="Question",
            expected_output="The answer is 42.",
        ),
        EvaluationCase(
            case_id="next-case",
            input="Another question",
            expected_output="The answer is 42.",
        ),
    )

    report = suite.evaluate(cases, lambda _: run_result())

    assert report.failed_cases == 2
    assert report.results[0].error_type == "JudgeEvaluationError"
    assert report.results[0].checks[0].name == "exact_output"
    assert report.results[0].checks[0].passed
    assert report.results[1].error_type == "JudgeEvaluationError"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"rubric": ""},
        {"rubric": "ok", "min_score": 2},
        {"rubric": "ok", "min_score": True},
        {"rubric": "ok", "max_reason_chars": 0},
    ],
)
def test_llm_judge_validates_configuration(kwargs) -> None:
    from agent_engineering.evaluation import LLMJudgeEvaluator

    kwargs.setdefault("rubric", "Accuracy.")
    with pytest.raises(ValueError):
        LLMJudgeEvaluator(FakeJudgeProvider('{"score": 1, "reason": "ok"}'), **kwargs)


def test_evaluation_check_validates_optional_score() -> None:
    from agent_engineering.evaluation import EvaluationCheck

    with pytest.raises(ValueError, match="score"):
        EvaluationCheck("judge", True, "ok", score=1.1)
