"""Deterministic regression checks for context-summary fixtures.

These checks are deliberately lexical, not semantic. They are useful for
catching known omissions and instruction leakage in curated fixtures, but do
not replace human review or model-based quality evaluation.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SummaryEvaluation:
    """Result of a deterministic summary fixture evaluation."""

    passed: bool
    missing_facts: tuple[str, ...]
    leaked_forbidden_phrases: tuple[str, ...]
    compression_ratio: float | None


def evaluate_summary(
    summary: str,
    *,
    required_facts: Sequence[str] = (),
    forbidden_phrases: Sequence[str] = (),
    source_characters: int | None = None,
) -> SummaryEvaluation:
    """Check exact fact markers, forbidden phrase leakage, and optional compression.

    Fact and forbidden-phrase checks are case-insensitive substring checks.
    Compression ratio is based on character counts, not model token usage.
    """
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("summary must be a non-empty string")
    if source_characters is not None and (
        not isinstance(source_characters, int)
        or isinstance(source_characters, bool)
        or source_characters < 1
    ):
        raise ValueError("source_characters must be a positive integer")

    normalized = summary.casefold()
    missing = tuple(fact for fact in required_facts if fact.casefold() not in normalized)
    leaked = tuple(
        phrase for phrase in forbidden_phrases if phrase.casefold() in normalized
    )
    ratio = len(summary) / source_characters if source_characters is not None else None
    return SummaryEvaluation(
        passed=not missing and not leaked,
        missing_facts=missing,
        leaked_forbidden_phrases=leaked,
        compression_ratio=ratio,
    )
