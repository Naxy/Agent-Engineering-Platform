"""Validated records for the persistent budget ledger."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum
from typing import Self

MAX_BUDGET_INTEGER = 2**63 - 1
USD_SCALE = 1_000_000
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")


def validate_id(value: str) -> None:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("budget identifiers must be bounded ASCII identifiers")


def validate_count(value: int, *, minimum: int = 0) -> None:
    if type(value) is not int or not minimum <= value <= MAX_BUDGET_INTEGER:
        raise ValueError("budget integers must be within the signed SQLite integer range")


def usd_to_units(value: Decimal | str | int | float) -> int:
    """Convert USD at the API boundary, rounding positive fractions up to a microdollar."""
    if type(value) not in (Decimal, str, int, float):
        raise ValueError("invalid USD amount")
    try:
        amount = Decimal(str(value))
    except ArithmeticError as error:
        raise ValueError("invalid USD amount") from error
    if not amount.is_finite() or amount < 0 or amount >= Decimal("9223372036855"):
        raise ValueError("invalid or overflowing USD amount")
    sign, digits, exponent = amount.as_tuple()
    shifted = Decimal((sign, digits, exponent + 6))
    units = int(shifted.to_integral_value(rounding=ROUND_CEILING))
    validate_count(units)
    return units


class BudgetScopeKind(StrEnum):
    TENANT = "tenant"
    USER = "user"
    AGENT = "agent"
    RUN = "run"


class ReservationState(StrEnum):
    RESERVED = "reserved"
    SETTLED = "settled"
    RELEASED = "released"
    OUTCOME_UNKNOWN = "outcome_unknown"


class SettlementStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNKNOWN = "unknown"
    OVERRUN = "overrun"


class SettlementSource(StrEnum):
    PROVIDER = "provider"
    RECONCILIATION = "reconciliation"


class BudgetEventType(StrEnum):
    CONFIGURE = "configure"
    RESERVE = "reserve"
    REJECT = "reject"
    SETTLE = "settle"
    RELEASE = "release"
    MARK_UNKNOWN = "mark_unknown"
    RECONCILE = "reconcile"


class BudgetReason(StrEnum):
    LIMIT_EXCEEDED = "limit_exceeded"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    NOT_DISPATCHED = "not_dispatched"
    PROVIDER_USAGE = "provider_usage"
    OPERATOR_RECONCILIATION = "operator_reconciliation"


def _timestamp(value: str) -> datetime:
    if not isinstance(value, str) or len(value) > 32:
        raise ValueError("expected an ISO 8601 UTC timestamp")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != UTC.utcoffset(None):
        raise ValueError("expected an ISO 8601 UTC timestamp")
    return parsed


def _versioned(created_at: str, updated_at: str, version: int) -> None:
    validate_count(version, minimum=1)
    if _timestamp(updated_at) < _timestamp(created_at):
        raise ValueError("updated_at precedes created_at")


def _fingerprint(kind: str, **content: object) -> str:
    payload = json.dumps(
        [kind, 1, content], sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def _check_fingerprint(value: str) -> None:
    if not isinstance(value, str) or _FINGERPRINT.fullmatch(value) is None:
        raise ValueError("expected a lowercase SHA-256 fingerprint")


class _Record:
    __slots__ = ()

    def to_dict(self) -> dict:
        # Normalize enum and tuple fields to JSON primitives.
        return json.loads(json.dumps(asdict(self)))


@dataclass(frozen=True, slots=True)
class BudgetAmounts(_Record):
    model_requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_units: int = 0

    def __post_init__(self) -> None:
        for field in fields(self):
            validate_count(getattr(self, field.name))


@dataclass(frozen=True, slots=True)
class BudgetUsage(_Record):
    """None represents a missing dimension, including unbounded limits."""

    model_requests: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_units: int | None = None

    def __post_init__(self) -> None:
        for value in asdict(self).values():
            if value is not None:
                validate_count(value)


@dataclass(frozen=True, slots=True)
class BudgetReadScope:
    """Tenant account selected by the trusted host after authorization."""

    tenant_account_id: str

    def __post_init__(self) -> None:
        validate_id(self.tenant_account_id)


@dataclass(frozen=True, slots=True)
class BudgetAccount(_Record):
    account_id: str
    tenant_account_id: str
    kind: BudgetScopeKind
    subject_id: str
    parent_account_id: str | None
    limits: BudgetUsage
    committed: BudgetAmounts
    reserved: BudgetAmounts
    created_at: str
    updated_at: str
    version: int = 1
    currency: str = "USD"
    scale: int = USD_SCALE
    concurrent_limit: int | None = None

    def __post_init__(self) -> None:
        for value in (self.account_id, self.tenant_account_id, self.subject_id):
            validate_id(value)
        if not isinstance(self.kind, BudgetScopeKind):
            raise ValueError("invalid account scope kind")
        if self.kind is BudgetScopeKind.TENANT:
            if self.parent_account_id is not None or self.tenant_account_id != self.account_id:
                raise ValueError("tenant accounts must be their own root")
        else:
            validate_id(self.parent_account_id)
            if self.account_id in (self.parent_account_id, self.tenant_account_id):
                raise ValueError("invalid child account identity")
        if self.currency != "USD" or type(self.scale) is not int or self.scale != USD_SCALE:
            raise ValueError("budget accounts use USD microdollars")
        if not isinstance(self.limits, BudgetUsage) or not all(
            isinstance(value, BudgetAmounts) for value in (self.committed, self.reserved)
        ):
            raise ValueError("invalid account amounts")
        if self.concurrent_limit is not None:
            validate_count(self.concurrent_limit)
        _versioned(self.created_at, self.updated_at, self.version)

    @classmethod
    def from_dict(cls, row: dict) -> Self:
        return cls(**(row | {
            "kind": BudgetScopeKind(row["kind"]),
            "limits": BudgetUsage(**row["limits"]),
            "committed": BudgetAmounts(**row["committed"]),
            "reserved": BudgetAmounts(**row["reserved"]),
        }))


@dataclass(frozen=True, slots=True)
class BudgetReservation(_Record):
    reservation_id: str
    tenant_account_id: str
    account_ids: tuple[str, ...]
    amounts: BudgetAmounts
    fingerprint: str
    state: ReservationState
    created_at: str
    updated_at: str
    version: int = 1
    run_id: str | None = None
    provider_attempt_id: str | None = None

    @staticmethod
    def request_fingerprint(
        *, tenant_account_id: str, account_ids: tuple[str, ...], amounts: BudgetAmounts,
        run_id: str | None = None, provider_attempt_id: str | None = None,
    ) -> str:
        return _fingerprint(
            "reserve", tenant_account_id=tenant_account_id, account_ids=account_ids,
            amounts=amounts.to_dict(), run_id=run_id, provider_attempt_id=provider_attempt_id,
        )

    def __post_init__(self) -> None:
        validate_id(self.reservation_id)
        validate_id(self.tenant_account_id)
        if (
            type(self.account_ids) is not tuple or not 1 <= len(self.account_ids) <= 4
            or self.account_ids[0] != self.tenant_account_id
        ):
            raise ValueError("expected root-first reservation account path")
        for account_id in self.account_ids:
            validate_id(account_id)
        if len(set(self.account_ids)) != len(self.account_ids):
            raise ValueError("duplicate reservation account")
        for key in (self.run_id, self.provider_attempt_id):
            if key is not None:
                validate_id(key)
        if not isinstance(self.amounts, BudgetAmounts) or not isinstance(
            self.state, ReservationState
        ):
            raise ValueError("invalid reservation amounts or state")
        _check_fingerprint(self.fingerprint)
        if self.fingerprint != self.request_fingerprint(
            tenant_account_id=self.tenant_account_id, account_ids=self.account_ids,
            amounts=self.amounts, run_id=self.run_id, provider_attempt_id=self.provider_attempt_id,
        ):
            raise ValueError("reservation fingerprint does not match request")
        _versioned(self.created_at, self.updated_at, self.version)

    @classmethod
    def from_dict(cls, row: dict) -> Self:
        if type(row["account_ids"]) is not list:
            raise ValueError("expected a serialized account list")
        return cls(**(row | {
            "account_ids": tuple(row["account_ids"]),
            "amounts": BudgetAmounts(**row["amounts"]),
            "state": ReservationState(row["state"]),
        }))


@dataclass(frozen=True, slots=True)
class BudgetSettlement(_Record):
    settlement_id: str
    tenant_account_id: str
    reservation_id: str
    actual: BudgetUsage
    status: SettlementStatus
    fingerprint: str
    source: SettlementSource
    recorded_at: str

    @staticmethod
    def settlement_fingerprint(
        *, tenant_account_id: str, reservation_id: str, actual: BudgetUsage,
        status: SettlementStatus, source: SettlementSource,
    ) -> str:
        return _fingerprint(
            "settle", tenant_account_id=tenant_account_id, reservation_id=reservation_id,
            actual=actual.to_dict(), status=status, source=source,
        )

    def __post_init__(self) -> None:
        for value in (self.settlement_id, self.tenant_account_id, self.reservation_id):
            validate_id(value)
        if not isinstance(self.actual, BudgetUsage) or not isinstance(
            self.status, SettlementStatus
        ) or not isinstance(self.source, SettlementSource):
            raise ValueError("invalid settlement evidence")
        missing = sum(value is None for value in asdict(self.actual).values())
        expected = (
            SettlementStatus.UNKNOWN if missing == 4 else
            SettlementStatus.PARTIAL if missing else SettlementStatus.COMPLETE
        )
        if self.status is not expected and (self.status is not SettlementStatus.OVERRUN or missing):
            raise ValueError("settlement status disagrees with known usage")
        _check_fingerprint(self.fingerprint)
        if self.fingerprint != self.settlement_fingerprint(
            tenant_account_id=self.tenant_account_id, reservation_id=self.reservation_id,
            actual=self.actual, status=self.status, source=self.source,
        ):
            raise ValueError("settlement fingerprint does not match evidence")
        _timestamp(self.recorded_at)

    @classmethod
    def from_dict(cls, row: dict) -> Self:
        return cls(**(row | {
            "actual": BudgetUsage(**row["actual"]),
            "status": SettlementStatus(row["status"]),
            "source": SettlementSource(row["source"]),
        }))


@dataclass(frozen=True, slots=True)
class BudgetEvent(_Record):
    sequence: int
    event_id: str
    tenant_account_id: str
    account_id: str
    event_type: BudgetEventType
    recorded_at: str
    reservation_id: str | None = None
    reason: BudgetReason | None = None
    before_version: int | None = None
    after_version: int | None = None

    def __post_init__(self) -> None:
        validate_count(self.sequence, minimum=1)
        for value in (self.event_id, self.tenant_account_id, self.account_id):
            validate_id(value)
        if self.reservation_id is not None:
            validate_id(self.reservation_id)
        if not isinstance(self.event_type, BudgetEventType) or (
            self.reason is not None and not isinstance(self.reason, BudgetReason)
        ):
            raise ValueError("invalid budget event type or reason")
        for version in (self.before_version, self.after_version):
            if version is not None:
                validate_count(version, minimum=1)
        if (
            self.before_version is not None and self.after_version is not None
            and self.after_version < self.before_version
        ):
            raise ValueError("event versions are out of order")
        _timestamp(self.recorded_at)

    @classmethod
    def from_dict(cls, row: dict) -> Self:
        return cls(**(row | {
            "event_type": BudgetEventType(row["event_type"]),
            "reason": BudgetReason(row["reason"]) if row["reason"] is not None else None,
        }))
