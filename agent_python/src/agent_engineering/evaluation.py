"""Deterministic evaluation primitives for Agent runs.

The first evaluation layer is intentionally provider-independent and
reproducible. It evaluates observable run outputs and counters; it does not
claim to measure semantic correctness or replace human review.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from agent_engineering.runtime import AgentRunResult


@dataclass(frozen=True, slots=True)
class EvaluationCase:
    """One reproducible input and its optional deterministic acceptance criteria."""

    case_id: str
    input: str
    expected_output: str | None = None
    required_phrases: tuple[str, ...] = ()
    forbidden_phrases: tuple[str, ...] = ()
    max_turns: int | None = None
    max_tool_calls: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.case_id, str) or not self.case_id.strip():
            raise ValueError("case_id must be a non-empty string")
        if not isinstance(self.input, str) or not self.input.strip():
            raise ValueError("input must be a non-empty string")
        if self.expected_output is not None and not isinstance(
            self.expected_output, str
        ):
            raise ValueError("expected_output must be a string or None")
        for name in ("required_phrases", "forbidden_phrases"):
            phrases = getattr(self, name)
            if isinstance(phrases, str):
                raise ValueError(f"{name} must be a sequence of non-empty strings")
            normalized = tuple(phrases)
            if any(not isinstance(item, str) or not item for item in normalized):
                raise ValueError(f"{name} must contain non-empty strings")
            object.__setattr__(self, name, normalized)
        if self.max_turns is not None and (
            not isinstance(self.max_turns, int)
            or isinstance(self.max_turns, bool)
            or self.max_turns < 1
        ):
            raise ValueError("max_turns must be a positive integer or None")
        if self.max_tool_calls is not None and (
            not isinstance(self.max_tool_calls, int)
            or isinstance(self.max_tool_calls, bool)
            or self.max_tool_calls < 0
        ):
            raise ValueError("max_tool_calls must be a non-negative integer or None")


@dataclass(frozen=True, slots=True)
class EvaluationCheck:
    """One named, explainable pass/fail assertion."""

    name: str
    passed: bool
    message: str


@dataclass(frozen=True, slots=True)
class CaseEvaluation:
    """Evaluation outcome for one case; run failures are represented explicitly."""

    case_id: str
    run_id: str | None
    checks: tuple[EvaluationCheck, ...]
    error_type: str | None = None

    @property
    def passed(self) -> bool:
        return self.error_type is None and bool(self.checks) and all(
            check.passed for check in self.checks
        )


@dataclass(frozen=True, slots=True)
class EvaluationReport:
    """Immutable aggregate report for one evaluation suite execution."""

    results: tuple[CaseEvaluation, ...]

    @property
    def total_cases(self) -> int:
        return len(self.results)

    @property
    def passed_cases(self) -> int:
        return sum(result.passed for result in self.results)

    @property
    def failed_cases(self) -> int:
        return self.total_cases - self.passed_cases

    @property
    def pass_rate(self) -> float:
        return self.passed_cases / self.total_cases if self.results else 0.0


class Evaluator(Protocol):
    """Contract for a deterministic check over a case and Agent run result."""

    def evaluate(
        self, case: EvaluationCase, result: AgentRunResult
    ) -> EvaluationCheck | None:
        """Return a check, or None when the case does not configure this criterion."""


class ExactOutputEvaluator:
    """Compare the final Agent output with an exact expected string."""

    def evaluate(
        self, case: EvaluationCase, result: AgentRunResult
    ) -> EvaluationCheck | None:
        if case.expected_output is None:
            return None
        passed = result.output == case.expected_output
        return EvaluationCheck(
            "exact_output",
            passed,
            "output matches expected text"
            if passed
            else "output does not exactly match expected text",
        )


class TextConstraintEvaluator:
    """Check required and forbidden output phrases using case-insensitive matching."""

    def evaluate(
        self, case: EvaluationCase, result: AgentRunResult
    ) -> EvaluationCheck | None:
        if not case.required_phrases and not case.forbidden_phrases:
            return None
        output = result.output.casefold()
        missing = tuple(
            phrase for phrase in case.required_phrases if phrase.casefold() not in output
        )
        forbidden = tuple(
            phrase for phrase in case.forbidden_phrases if phrase.casefold() in output
        )
        passed = not missing and not forbidden
        details = []
        if missing:
            details.append(f"missing required phrases: {', '.join(missing)}")
        if forbidden:
            details.append(f"found forbidden phrases: {', '.join(forbidden)}")
        return EvaluationCheck(
            "text_constraints",
            passed,
            "; ".join(details) if details else "all text constraints satisfied",
        )


class RunBudgetEvaluator:
    """Check observable Agent turn and tool-call counters against case limits."""

    def evaluate(
        self, case: EvaluationCase, result: AgentRunResult
    ) -> EvaluationCheck | None:
        if case.max_turns is None and case.max_tool_calls is None:
            return None
        violations = []
        if case.max_turns is not None and result.turns > case.max_turns:
            violations.append(f"turns {result.turns} > limit {case.max_turns}")
        if case.max_tool_calls is not None and result.tool_calls > case.max_tool_calls:
            violations.append(
                f"tool_calls {result.tool_calls} > limit {case.max_tool_calls}"
            )
        return EvaluationCheck(
            "run_budget",
            not violations,
            "; ".join(violations) if violations else "run stayed within configured limits",
        )


Runner = Callable[[str], AgentRunResult]


class EvaluationSuite:
    """Run cases and aggregate deterministic evaluator checks."""

    def __init__(
        self,
        evaluators: Sequence[Evaluator] | None = None,
    ) -> None:
        selected = tuple(
            evaluators
            if evaluators is not None
            else (
                ExactOutputEvaluator(),
                TextConstraintEvaluator(),
                RunBudgetEvaluator(),
            )
        )
        if not selected:
            raise ValueError("at least one evaluator is required")
        self.evaluators = selected

    def evaluate(self, cases: Sequence[EvaluationCase], runner: Runner) -> EvaluationReport:
        case_ids = [case.case_id for case in cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("evaluation case IDs must be unique")
        results = []
        for case in cases:
            try:
                run_result = runner(case.input)
                if not isinstance(run_result, AgentRunResult):
                    raise TypeError("runner must return an AgentRunResult")
            except Exception as exc:
                results.append(
                    CaseEvaluation(
                        case_id=case.case_id,
                        run_id=None,
                        checks=(),
                        error_type=type(exc).__name__,
                    )
                )
                continue
            checks = tuple(
                check
                for evaluator in self.evaluators
                if (check := evaluator.evaluate(case, run_result)) is not None
            )
            results.append(
                CaseEvaluation(
                    case_id=case.case_id,
                    run_id=run_result.run_id,
                    checks=checks,
                )
            )
        return EvaluationReport(tuple(results))
