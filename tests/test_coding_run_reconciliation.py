from __future__ import annotations

import pytest

from agent_engineering.coding_run_reconciliation import (
    PatchReconciliationState,
    PatchRecoveryAction,
    ValidationRecoveryAction,
    decide_interrupted_validation_recovery,
    reconcile_patch_hashes,
)

EXPECTED = "a" * 64
REPLACEMENT = "b" * 64
OTHER = "c" * 64


@pytest.mark.parametrize(
    ("observed", "state", "action"),
    [
        (REPLACEMENT, PatchReconciliationState.APPLIED,
         PatchRecoveryAction.COMPLETE_OPERATION),
        (EXPECTED, PatchReconciliationState.NOT_APPLIED,
         PatchRecoveryAction.RETRY_AS_NEW_OPERATION),
        (OTHER, PatchReconciliationState.CONFLICT, PatchRecoveryAction.NEEDS_REVIEW),
        (None, PatchReconciliationState.CONFLICT, PatchRecoveryAction.NEEDS_REVIEW),
    ],
)
def test_reconcile_existing_file_hashes(observed, state, action):
    result = reconcile_patch_hashes(
        expected_sha256=EXPECTED,
        replacement_sha256=REPLACEMENT,
        observed_sha256=observed,
    )

    assert result.state is state
    assert result.action is action


def test_reconcile_new_file_not_created_yet():
    result = reconcile_patch_hashes(
        expected_sha256=None,
        replacement_sha256=REPLACEMENT,
        observed_sha256=None,
    )

    assert result.state is PatchReconciliationState.NOT_APPLIED
    assert result.action is PatchRecoveryAction.RETRY_AS_NEW_OPERATION


def test_reconcile_new_file_already_created():
    result = reconcile_patch_hashes(
        expected_sha256=None,
        replacement_sha256=REPLACEMENT,
        observed_sha256=REPLACEMENT,
    )

    assert result.state is PatchReconciliationState.APPLIED
    assert result.action is PatchRecoveryAction.COMPLETE_OPERATION


@pytest.mark.parametrize(
    ("retry_safe", "quiesced", "expected"),
    [
        (True, True, ValidationRecoveryAction.RETRY_AS_NEW_OPERATION),
        (True, False, ValidationRecoveryAction.NEEDS_REVIEW),
        (False, True, ValidationRecoveryAction.NEEDS_REVIEW),
        (False, False, ValidationRecoveryAction.NEEDS_REVIEW),
    ],
)
def test_validation_retry_requires_policy_and_quiescence(
    retry_safe, quiesced, expected
):
    assert decide_interrupted_validation_recovery(
        retry_safe=retry_safe,
        prior_process_quiesced=quiesced,
    ) is expected


@pytest.mark.parametrize(
    ("expected", "replacement", "observed"),
    [
        ("A" * 64, REPLACEMENT, REPLACEMENT),
        ("not-a-hash", REPLACEMENT, REPLACEMENT),
        (EXPECTED, "bad", REPLACEMENT),
        (EXPECTED, REPLACEMENT, "0" * 63),
    ],
)
def test_patch_reconciliation_rejects_invalid_hashes(expected, replacement, observed):
    with pytest.raises(ValueError):
        reconcile_patch_hashes(
            expected_sha256=expected,
            replacement_sha256=replacement,
            observed_sha256=observed,
        )


@pytest.mark.parametrize(("retry_safe", "quiesced"), [(1, True), (True, 0)])
def test_validation_recovery_requires_boolean_evidence(retry_safe, quiesced):
    with pytest.raises(TypeError):
        decide_interrupted_validation_recovery(
            retry_safe=retry_safe,
            prior_process_quiesced=quiesced,
        )
