"""Fail-closed recovery decisions for durable Coding Agent side effects.

These helpers inspect persisted intent evidence and an observed workspace state.
They do not mutate files, launch processes, or persist journal transitions.
Callers must persist resulting transitions through lease-fenced store methods.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class PatchReconciliationState(StrEnum):
    """Relationship between the observed target and a patch hash."""

    NOT_APPLIED = "not_applied"
    APPLIED = "applied"
    CONFLICT = "conflict"


class PatchRecoveryAction(StrEnum):
    """Safe next action after inspecting an interrupted patch operation."""

    COMPLETE_OPERATION = "complete_operation"
    RETRY_AS_NEW_OPERATION = "retry_as_new_operation"
    NEEDS_REVIEW = "needs_review"


class ValidationRecoveryAction(StrEnum):
    """Safe next action after an interrupted validation process."""

    RETRY_AS_NEW_OPERATION = "retry_as_new_operation"
    NEEDS_REVIEW = "needs_review"


@dataclass(frozen=True, slots=True)
class PatchReconciliation:
    """Hash-based observation for one interrupted file replacement."""

    state: PatchReconciliationState
    expected_sha256: str | None
    replacement_sha256: str
    observed_sha256: str | None

    @property
    def action(self) -> PatchRecoveryAction:
        if self.state is PatchReconciliationState.APPLIED:
            return PatchRecoveryAction.COMPLETE_OPERATION
        if self.state is PatchReconciliationState.NOT_APPLIED:
            return PatchRecoveryAction.RETRY_AS_NEW_OPERATION
        return PatchRecoveryAction.NEEDS_REVIEW


def reconcile_patch_hashes(
    *,
    expected_sha256: str | None,
    replacement_sha256: str,
    observed_sha256: str | None,
) -> PatchReconciliation:
    """Classify a patch crash window without changing the target.

    None represents a missing file. For a create operation, expected_sha256
    is None. A target matching neither expected nor replacement is a conflict
    and must never be overwritten automatically.
    """
    _validate_optional_sha256(expected_sha256, "expected_sha256")
    _validate_sha256(replacement_sha256, "replacement_sha256")
    _validate_optional_sha256(observed_sha256, "observed_sha256")

    if observed_sha256 == replacement_sha256:
        state = PatchReconciliationState.APPLIED
    elif observed_sha256 == expected_sha256:
        state = PatchReconciliationState.NOT_APPLIED
    else:
        state = PatchReconciliationState.CONFLICT

    return PatchReconciliation(
        state=state,
        expected_sha256=expected_sha256,
        replacement_sha256=replacement_sha256,
        observed_sha256=observed_sha256,
    )


def decide_interrupted_validation_recovery(
    *,
    retry_safe: bool,
    prior_process_quiesced: bool,
) -> ValidationRecoveryAction:
    """Require host retry policy and proof the previous process is gone.

    A lease takeover alone does not prove that a validation subprocess stopped.
    If either condition is false, recovery fails closed to review. A permitted
    retry must create a new operation record rather than replay the old entry.
    """
    if not isinstance(retry_safe, bool):
        raise TypeError("retry_safe must be a bool")
    if not isinstance(prior_process_quiesced, bool):
        raise TypeError("prior_process_quiesced must be a bool")
    if retry_safe and prior_process_quiesced:
        return ValidationRecoveryAction.RETRY_AS_NEW_OPERATION
    return ValidationRecoveryAction.NEEDS_REVIEW


def _validate_optional_sha256(value: str | None, name: str) -> None:
    if value is not None:
        _validate_sha256(value, name)


def _validate_sha256(value: str, name: str) -> None:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(
            f"{name} must be a lowercase 64-character SHA-256 hex digest"
        )
