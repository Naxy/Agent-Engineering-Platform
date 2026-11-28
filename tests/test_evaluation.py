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
