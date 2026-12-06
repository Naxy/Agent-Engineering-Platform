from dataclasses import FrozenInstanceError, replace
from decimal import Decimal

import pytest

from agent_engineering.budget_models import (
    MAX_BUDGET_INTEGER,
    BudgetAccount,
    BudgetAmounts,
    BudgetEvent,
    BudgetEventType,
    BudgetReadScope,
    BudgetReservation,
    BudgetScopeKind,
    BudgetSettlement,
    BudgetUsage,
    ReservationState,
    SettlementSource,
    SettlementStatus,
    usd_to_units,
)

NOW = "2026-12-06T00:00:00+00:00"


def test_budget_records_round_trip_through_json_primitives():
    amounts = BudgetAmounts(1, 2, 3, 4)
    account = BudgetAccount(
        "t", "t", BudgetScopeKind.TENANT, "tenant", None,
        BudgetUsage(cost_units=100), BudgetAmounts(), BudgetAmounts(), NOW, NOW,
    )
    request = {"tenant_account_id": "t", "account_ids": ("t", "u"), "amounts": amounts}
    reservation = BudgetReservation(
        reservation_id="attempt", **request, state=ReservationState.RESERVED,
        created_at=NOW, updated_at=NOW,
        fingerprint=BudgetReservation.request_fingerprint(**request),
    )
    evidence = {
        "tenant_account_id": "t", "reservation_id": "attempt",
        "actual": BudgetUsage(model_requests=1, cost_units=0),
        "status": SettlementStatus.PARTIAL, "source": SettlementSource.PROVIDER,
    }
    settlement = BudgetSettlement(
        settlement_id="settled", **evidence, recorded_at=NOW,
        fingerprint=BudgetSettlement.settlement_fingerprint(**evidence),
    )
    event = BudgetEvent(1, "event", "t", "t", BudgetEventType.SETTLE, NOW, "attempt")
    for record in (account, reservation, settlement, event):
        assert type(record).from_dict(record.to_dict()) == record
    assert settlement.to_dict()["actual"]["input_tokens"] is None
    assert settlement.to_dict()["actual"]["cost_units"] == 0
    with pytest.raises(FrozenInstanceError):
        account.version = 2
    with pytest.raises(ValueError, match="fingerprint"):
        replace(reservation, amounts=BudgetAmounts(2))
    with pytest.raises(ValueError, match="status"):
        replace(settlement, status=SettlementStatus.COMPLETE)


@pytest.mark.parametrize("invalid", [-1, True, 1.25, MAX_BUDGET_INTEGER + 1])
def test_integer_domain_rejects_non_integer_negative_and_overflow(invalid):
    with pytest.raises(ValueError):
        BudgetAmounts(cost_units=invalid)
    with pytest.raises(ValueError):
        BudgetUsage(input_tokens=invalid)


@pytest.mark.parametrize("invalid", [True, "-0.01", "NaN", "Infinity", "9223372036854.775808"])
def test_invalid_conversion(invalid):
    with pytest.raises(ValueError):
        usd_to_units(invalid)


def test_usd_boundary_and_rounding():
    assert usd_to_units(0.1) == 100_000
    assert usd_to_units(Decimal("0.0000010000000000000000000000000000000000000000001")) == 2
    assert usd_to_units("1e-1000") == 1
    assert usd_to_units("9223372036854.775807") == MAX_BUDGET_INTEGER


def test_invalid_scope_version_and_tenant_identity():
    with pytest.raises(ValueError):
        BudgetReadScope("bad tenant")
    account = BudgetAccount(
        "t", "t", BudgetScopeKind.TENANT, "tenant", None,
        BudgetUsage(), BudgetAmounts(), BudgetAmounts(), NOW, NOW,
    )
    for change in (
        {"scale": True}, {"currency": "EUR"}, {"version": 0},
        {"tenant_account_id": "other"}, {"updated_at": "2025-12-06T00:00:00+00:00"},
    ):
        with pytest.raises(ValueError):
            replace(account, **change)
