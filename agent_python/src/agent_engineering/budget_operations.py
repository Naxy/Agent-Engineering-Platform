"""Tenant-scoped operator inspection of an existing SQLite budget ledger."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from agent_engineering.budget_models import (
    BudgetAccount,
    BudgetEventType,
    BudgetReadScope,
    BudgetReservation,
    BudgetScopeKind,
    BudgetSettlement,
    BudgetUsage,
    ReservationState,
    SettlementSource,
    validate_id,
)
from agent_engineering.budget_store import (
    BudgetSchemaError,
    SQLiteBudgetStore,
    _account,
    _amounts,
    _lifecycle_event_id,
    _LifecycleRequest,
    _page_limit,
    _scope_id,
)


def _digest_event(prefix: str, key: str, account_id: str) -> str:
    digest = hashlib.sha256(f"{key}\0{account_id}".encode()).hexdigest()
    return f"{prefix}:{digest}"


@contextmanager
def _diagnostic_errors() -> Iterator[None]:
    try:
        yield
    except (sqlite3.Error, BudgetSchemaError, ValueError, TypeError, OverflowError):
        raise BudgetSchemaError(
            "budget inspection unavailable; check the database path, v4 schema and ledger integrity"
        ) from None


class BudgetOperations:
    """Read-only API. The trusted caller supplies an already authorized tenant."""

    def __init__(self, path: str | Path, scope: BudgetReadScope) -> None:
        self._tenant = _scope_id(scope)
        self._scope = scope
        self._store = SQLiteBudgetStore(path, read_only=True)

    def account(self, account_id: str) -> list[dict] | None:
        """Return one root-first hierarchy, with occupancy in the same snapshot."""
        validate_id(account_id)
        with _diagnostic_errors(), self._store._connection() as db:
            path = []
            while account_id is not None:
                account = self._store._get_account(db, self._tenant, account_id)
                if account is None and not path:
                    return None
                if account is None or len(path) == 4:
                    raise BudgetSchemaError("invalid account hierarchy")
                record = account.to_dict()
                del record["subject_id"]
                record["concurrent_occupied"] = db.execute(
                    """SELECT COUNT(*) FROM budget_reservation_accounts a
                       JOIN budget_reservations r USING (tenant_account_id, reservation_id)
                       WHERE a.tenant_account_id = ? AND a.account_id = ?
                         AND r.state IN ('reserved', 'outcome_unknown')""",
                    (self._tenant, account_id),
                ).fetchone()[0]
                path.append(record)
                account_id = account.parent_account_id
            path.reverse()
            if [row["kind"] for row in path] != list(BudgetScopeKind)[: len(path)]:
                raise BudgetSchemaError("invalid account hierarchy")
            return path

    def reservation(self, reservation_id: str) -> dict | None:
        """Return reservation and durable dispatch evidence. Page related records separately."""
        validate_id(reservation_id)
        with _diagnostic_errors(), self._store._connection() as db:
            row = db.execute(
                """SELECT * FROM budget_reservations
                   WHERE tenant_account_id = ? AND reservation_id = ?""",
                (self._tenant, reservation_id),
            ).fetchone()
            if row is None:
                return None
            reservation = _reservation_summary(self._store._reservation(db, row))
            dispatch = db.execute(
                """SELECT COUNT(*) FROM budget_lifecycle_operations
                   WHERE tenant_account_id = ? AND reservation_id = ? AND action = 'dispatch'""",
                (self._tenant, reservation_id),
            ).fetchone()[0]
            return reservation | {
                "dispatch_tracked": bool(row["dispatch_tracked"]),
                "dispatch_operations": dispatch,
                "held": _held(row),
            }

    def settlements(
        self,
        reservation_id: str,
        *,
        after_id: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        with _diagnostic_errors():
            return [
                {key: value for key, value in record.to_dict().items() if key != "fingerprint"}
                for record in self._store.list_settlements(
                    self._scope,
                    reservation_id,
                    after_id=after_id,
                    limit=limit,
                )
            ]

    def pending(self, *, after_id: str | None = None, limit: int = 50) -> list[dict]:
        with _diagnostic_errors():
            return [
                _reservation_summary(row)
                for row in self._store.list_pending(self._scope, after_id=after_id, limit=limit)
            ]

    def recovery(
        self,
        *,
        older_than: datetime,
        after_id: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        with _diagnostic_errors():
            return [
                _reservation_summary(row.reservation)
                | {"can_release_unused": row.can_release_unused}
                for row in self._store.list_recovery_candidates(
                    self._scope,
                    older_than=older_than,
                    after_id=after_id,
                    limit=limit,
                )
            ]

    def events(
        self,
        *,
        after_sequence: int = 0,
        account_id: str | None = None,
        reservation_id: str | None = None,
        event_type: BudgetEventType | None = None,
        limit: int = 50,
    ) -> list[dict]:
        with _diagnostic_errors():
            return [
                {key: value for key, value in row.to_dict().items() if key != "event_id"}
                for row in self._store.list_events(
                    self._scope,
                    after_sequence=after_sequence,
                    account_id=account_id,
                    reservation_id=reservation_id,
                    event_type=event_type,
                    limit=limit,
                )
            ]

    def verify(
        self,
        *,
        subject: str,
        after_id: str | None = None,
        limit: int = 50,
    ) -> dict:
        """Verify one read snapshot. A complete audit requires a fixed backup across pages."""
        _page_limit(limit)
        if after_id is not None:
            validate_id(after_id)
        if subject not in ("account", "reservation"):
            raise ValueError("verification subject must be account or reservation")
        table = "budget_accounts" if subject == "account" else "budget_reservations"
        key = f"{subject}_id"
        with _diagnostic_errors(), self._store._connection() as db:
            rows = db.execute(
                f"""SELECT * FROM {table} WHERE tenant_account_id = ? AND {key} > ?
                    ORDER BY {key} LIMIT ?""",
                (self._tenant, after_id or "", limit),
            ).fetchall()
            findings = []
            for row in rows:
                try:
                    codes = (
                        _verify_account(db, row)
                        if subject == "account"
                        else _verify_reservation(db, row)
                    )
                except (ValueError, TypeError, OverflowError):
                    codes = [_finding("invalid_durable_record")]
                findings.extend({"id": row[key], **code} for code in codes)
            relationships = _orphan_findings(db, self._tenant) if after_id is None else []
        return {
            "findings": relationships + findings,
            "checked": len(rows),
            "next_after_id": rows[-1][key] if len(rows) == limit else None,
        }


def _reservation_summary(record: BudgetReservation) -> dict:
    excluded = {"fingerprint", "run_id", "provider_attempt_id"}
    return {key: value for key, value in record.to_dict().items() if key not in excluded}


def _held(row: sqlite3.Row) -> dict:
    amounts = _amounts(row, "amount")
    if row["state"] not in ("reserved", "outcome_unknown"):
        return dict.fromkeys(amounts, 0)
    return {
        name: amount if row[f"hold_{name}"] is None else row[f"hold_{name}"]
        for name, amount in amounts.items()
    }


def _finding(code: str, *, dimension: str | None = None, indeterminate: bool = False) -> dict:
    result = {"code": code, "status": "indeterminate" if indeterminate else "inconsistent"}
    if dimension is not None:
        result["dimension"] = dimension
    return result


def _orphan_findings(db: sqlite3.Connection, tenant: str) -> list[dict]:
    findings = []
    for table, parents in (
        ("budget_reservation_accounts", ("account", "reservation")),
        ("budget_settlements", ("reservation",)),
        ("budget_lifecycle_operations", ("reservation",)),
        ("budget_events", ("account", "reservation")),
        ("budget_reservation_rejections", ("account",)),
    ):
        for parent in parents:
            key = f"{parent}_id"
            parent_table = "budget_accounts" if parent == "account" else "budget_reservations"
            if db.execute(
                f"""SELECT 1 FROM {table} child WHERE child.tenant_account_id = ?
                    AND child.{key} IS NOT NULL AND NOT EXISTS (
                      SELECT 1 FROM {parent_table} parent
                      WHERE parent.tenant_account_id = child.tenant_account_id
                        AND parent.{key} = child.{key}) LIMIT 1""",
                (tenant,),
            ).fetchone():
                findings.append(_finding(f"{table}_invalid_{parent}_reference"))
    return findings


def _event(
    db: sqlite3.Connection,
    row: sqlite3.Row,
    event_id: str,
    account_id: str,
    *,
    release: bool = False,
) -> sqlite3.Row | None:
    # Release evidence may follow the fixed hash with a marker. "{" sorts above
    # all characters allowed in budget identifiers.
    condition = "event_id >= ? AND event_id < ?" if release else "event_id = ?"
    keys = (event_id, event_id + "{") if release else (event_id,)
    matches = db.execute(
        f"""SELECT * FROM budget_events WHERE tenant_account_id = ? AND reservation_id = ?
            AND account_id = ? AND {condition} LIMIT 2""",
        (row["tenant_account_id"], row["reservation_id"], account_id, *keys),
    ).fetchall()
    return matches[0] if len(matches) == 1 else None


def _verify_release_fingerprint(
    operation: sqlite3.Row,
    markers: set[str],
    record: BudgetReservation,
) -> dict | None:
    if len(markers) != 1:
        return _finding("missing_or_inconsistent_release_evidence")
    marker = next(iter(markers))
    cutoff = None
    if marker.startswith(":before:"):
        try:
            cutoff = datetime.fromisoformat(marker.removeprefix(":before:"))
        except ValueError:
            return _finding("invalid_release_cutoff_evidence")
        if cutoff.utcoffset() != timedelta(0) or not (
            datetime.fromisoformat(record.created_at)
            < cutoff
            <= datetime.fromisoformat(record.updated_at)
        ):
            return _finding("invalid_release_cutoff_evidence")
    expected = _LifecycleRequest(
        operation["tenant_account_id"],
        operation["reservation_id"],
        operation["operation_id"],
        "release",
        recovery_before=cutoff,
    )
    if marker and marker != expected.release_evidence:
        return _finding("invalid_release_cutoff_evidence")
    if operation["fingerprint"] == expected.fingerprint:
        return None
    if not marker:
        # Historical v4 releases do not distinguish direct release from cutoff recovery.
        return _finding("historical_release_fingerprint_indeterminate", indeterminate=True)
    return _finding("lifecycle_fingerprint_mismatch")


def _verify_reservation(db: sqlite3.Connection, row: sqlite3.Row) -> list[dict]:
    try:
        record = SQLiteBudgetStore._reservation(db, row)
    except (BudgetSchemaError, ValueError, TypeError):
        return [_finding("invalid_reservation_path_or_record")]
    tenant, reservation_id = record.tenant_account_id, record.reservation_id
    path = record.account_ids
    issues = set()
    release_finding = None
    evidence_count = len(path)
    last_sequence = 0
    for account in path:
        event = _event(
            db, row, _digest_event("budget", f"budget:reserve\0{reservation_id}", account), account
        )
        if event is None or event["event_type"] != "reserve":
            issues.add("missing_or_invalid_reserve_event")
        else:
            last_sequence = max(last_sequence, event["sequence"])

    state = ReservationState.RESERVED
    version = 1
    tracked = bool(row["dispatch_tracked"])
    recorded_at = datetime.fromisoformat(record.created_at)
    observed = _amounts(row, "amount")
    for name in observed:
        observed[name] = None
    expected_hold = _amounts(row, "amount")
    settlement_count = 0
    operations = db.execute(
        """SELECT * FROM budget_lifecycle_operations WHERE tenant_account_id = ?
           AND reservation_id = ? ORDER BY rowid""",
        (tenant, reservation_id),
    )
    for operation in operations:
        operation_id, action = operation["operation_id"], operation["action"]
        targets = path[-1:] if action == "dispatch" else path
        settlement = SQLiteBudgetStore._get_settlement(db, tenant, operation_id)
        version += 1
        if action == "dispatch":
            if not tracked or state != ReservationState.RESERVED:
                issues.add("invalid_lifecycle_transition")
            state = ReservationState.OUTCOME_UNKNOWN
            kind = "mark_unknown"
            expected = _LifecycleRequest(tenant, reservation_id, operation_id, "dispatch")
            if operation["fingerprint"] != expected.fingerprint:
                issues.add("lifecycle_fingerprint_mismatch")
        elif action == "release":
            if not tracked or state != ReservationState.RESERVED:
                issues.add("invalid_lifecycle_transition")
            state = ReservationState.RELEASED
            kind = "release"
        elif settlement is None or settlement.reservation_id != reservation_id:
            issues.add("missing_or_invalid_settlement")
            continue
        else:
            settlement_count += 1
            actual = settlement.actual.to_dict()
            if state != ReservationState.OUTCOME_UNKNOWN and not (
                not tracked
                and state == ReservationState.RESERVED
                and settlement.source == SettlementSource.RECONCILIATION
            ):
                issues.add("invalid_lifecycle_transition")
            expected = _LifecycleRequest(
                tenant,
                reservation_id,
                operation_id,
                "settle",
                settlement.actual,
                settlement.source,
            )
            if operation["fingerprint"] != expected.fingerprint:
                issues.add("lifecycle_fingerprint_mismatch")
            if None in actual.values():
                state = ReservationState.OUTCOME_UNKNOWN
                kind = "mark_unknown"
                for name, value in actual.items():
                    if value is not None:
                        expected_hold[name] = max(expected_hold[name], value)
                        observed[name] = max(observed[name] or 0, value)
            else:
                state = ReservationState.SETTLED
                kind = (
                    "reconcile"
                    if settlement.source == SettlementSource.RECONCILIATION
                    else "settle"
                )
                if any(value < (observed[name] or 0) for name, value in actual.items()):
                    issues.add("settlement_contradicts_prior_usage")
                originals = record.amounts.to_dict()
                overrun = any(value > originals[name] for name, value in actual.items())
                if (settlement.status == "overrun") != overrun:
                    issues.add("settlement_status_mismatch")
                expected_hold = dict.fromkeys(expected_hold, 0)
        release_markers = set()
        for account in targets:
            evidence_count += 1
            event_id = _lifecycle_event_id(operation_id, account)
            event = _event(db, row, event_id, account, release=action == "release")
            reason = {
                "mark_unknown": "insufficient_evidence",
                "settle": "provider_usage",
                "release": "not_dispatched",
                "reconcile": "operator_reconciliation",
            }[kind]
            if event is None or event["event_type"] != kind or event["reason"] != reason:
                issues.add("missing_or_invalid_lifecycle_event")
                continue
            if action == "release":
                release_markers.add(event["event_id"][len(event_id) :])
            if event["sequence"] <= last_sequence or (
                action == "dispatch"
                and (event["before_version"], event["after_version"]) != (version - 1, version)
            ):
                issues.add("lifecycle_event_order_or_version")
            last_sequence = event["sequence"]
            event_time = datetime.fromisoformat(event["recorded_at"])
            # Dispatch uses reservation time; other events may use a later account clock.
            if event_time < recorded_at:
                issues.add("lifecycle_timestamp_regression")
            if action == "release" and event_time < datetime.fromisoformat(record.updated_at):
                issues.add("reservation_timestamp_mismatch")
        if settlement is not None and action == "settle":
            settlement_time = datetime.fromisoformat(settlement.recorded_at)
            if settlement_time < recorded_at:
                issues.add("lifecycle_timestamp_regression")
            recorded_at = settlement_time
        elif action == "dispatch" and event is not None:
            recorded_at = datetime.fromisoformat(event["recorded_at"])
        elif action == "release":
            release_finding = _verify_release_fingerprint(operation, release_markers, record)

    stored_settlements = db.execute(
        """SELECT COUNT(*) FROM budget_settlements WHERE tenant_account_id = ?
           AND reservation_id = ?""",
        (tenant, reservation_id),
    ).fetchone()[0]
    stored_events = db.execute(
        """SELECT COUNT(*) FROM budget_events WHERE tenant_account_id = ?
           AND reservation_id = ?""",
        (tenant, reservation_id),
    ).fetchone()[0]
    if stored_settlements != settlement_count or stored_events != evidence_count:
        issues.add("unmatched_lifecycle_evidence")
    updated_at = datetime.fromisoformat(record.updated_at)
    if state != record.state or version != record.version:
        issues.add("reservation_state_or_version_mismatch")
    if updated_at < recorded_at or (
        state != ReservationState.RELEASED and updated_at != recorded_at
    ):
        issues.add("reservation_timestamp_mismatch")
    stored_hold = _amounts(row, "hold")
    effective_hold = {
        name: getattr(record.amounts, name) if value is None else value
        for name, value in stored_hold.items()
    }
    if effective_hold != expected_hold:
        issues.add("reservation_hold_mismatch")
    findings = [_finding(code) for code in sorted(issues)]
    if release_finding is not None:
        findings.append(release_finding)
    return findings


def _verify_account(db: sqlite3.Connection, row: sqlite3.Row) -> list[dict]:
    try:
        account = _account(row)
    except (ValueError, TypeError):
        return [_finding("invalid_account_record")]

    tenant, account_id = account.tenant_account_id, account.account_id
    findings = []
    if (
        account.parent_account_id is not None
        and db.execute(
            """SELECT 1 FROM budget_accounts WHERE tenant_account_id = ? AND account_id = ?
           AND kind = ?""",
            (tenant, account.parent_account_id, row["parent_kind"]),
        ).fetchone()
        is None
    ):
        findings.append(_finding("invalid_account_parent"))

    reserved = dict.fromkeys(account.reserved.to_dict(), 0)
    committed = reserved.copy()
    uncertain = set()
    for reservation in db.execute(
        """SELECT r.* FROM budget_reservation_accounts a
           JOIN budget_reservations r USING (tenant_account_id, reservation_id)
           WHERE a.tenant_account_id = ? AND a.account_id = ?""",
        (tenant, account_id),
    ):
        key = reservation["reservation_id"]
        for name, value in _held(reservation).items():
            reserved[name] += value
        if reservation["state"] == "outcome_unknown":
            # Partial observations can be revised upward. None of the final totals is exact.
            uncertain.update(committed)
        if reservation["state"] != "settled":
            continue
        evidence = db.execute(
            """SELECT s.* FROM budget_settlements s
               JOIN budget_lifecycle_operations op ON op.operation_id = s.settlement_id
                 AND op.tenant_account_id = s.tenant_account_id
                 AND op.reservation_id = s.reservation_id AND op.action = 'settle'
               WHERE s.tenant_account_id = ? AND s.reservation_id = ?
                 AND s.status IN ('complete', 'overrun') LIMIT 2""",
            (tenant, key),
        ).fetchall()
        if len(evidence) != 1:
            if not any(finding["code"] == "invalid_committed_evidence" for finding in findings):
                findings.append(_finding("invalid_committed_evidence"))
            uncertain.update(committed)
            continue
        settlement = SQLiteBudgetStore._settlement(evidence[0])
        for name, value in settlement.actual.to_dict().items():
            committed[name] += value

    for name, value in reserved.items():
        if value != getattr(account.reserved, name):
            findings.append(_finding("reserved_projection_drift", dimension=name))
    for name, value in committed.items():
        projected = getattr(account.committed, name)
        if projected < value or (name not in uncertain and projected != value):
            findings.append(_finding("committed_projection_drift", dimension=name))
        elif name in uncertain:
            findings.append(
                _finding("committed_usage_indeterminate", dimension=name, indeterminate=True)
            )

    if not _account_history_valid(db, account):
        findings.append(_finding("account_event_version_or_timestamp_mismatch"))
    return findings


def _account_history_valid(db: sqlite3.Connection, account: BudgetAccount) -> bool:
    db.create_function("budget_dispatch_event", 2, _lifecycle_event_id)
    rows = db.execute(
        """SELECT e.* FROM budget_events e
           WHERE e.tenant_account_id = ? AND e.account_id = ?
             AND NOT (e.event_type = 'mark_unknown' AND EXISTS (
               SELECT 1 FROM budget_lifecycle_operations op
               WHERE op.tenant_account_id = e.tenant_account_id
                 AND op.reservation_id = e.reservation_id AND op.action = 'dispatch'
                 AND e.event_id = budget_dispatch_event(op.operation_id, e.account_id)))
           ORDER BY e.sequence""",
        (account.tenant_account_id, account.account_id),
    )
    created = datetime.fromisoformat(account.created_at)
    opening = next(rows, None)
    if (
        opening is None
        or opening["event_type"] != "configure"
        or (
            opening["before_version"] is not None
            or opening["after_version"] != 1
            or datetime.fromisoformat(opening["recorded_at"]) != created
        )
    ):
        return False
    version, timestamp = 1, created
    for row in rows:
        kind = row["event_type"]
        if kind == "configure":
            return False
        after = version + (kind != "reject")
        current = datetime.fromisoformat(row["recorded_at"])
        if (row["before_version"], row["after_version"]) != (version, after):
            return False
        if kind != "reject":
            if current < timestamp:
                return False
            timestamp = current
        version = after
    return version == account.version and timestamp == datetime.fromisoformat(account.updated_at)


def reconcile(
    store: SQLiteBudgetStore,
    scope: BudgetReadScope,
    reservation_id: str,
    *,
    operation_id: str,
    actual: BudgetUsage,
) -> BudgetSettlement:
    """Trusted host action after authorization and independent usage verification."""
    if not isinstance(actual, BudgetUsage) or None in actual.to_dict().values():
        raise ValueError("reconciliation requires complete verified usage")
    return store.settle(
        scope,
        reservation_id,
        actual,
        operation_id=operation_id,
        source=SettlementSource.RECONCILIATION,
    )


def recover_unused(
    store: SQLiteBudgetStore,
    scope: BudgetReadScope,
    reservation_id: str,
    *,
    operation_id: str,
    older_than: datetime,
) -> BudgetReservation:
    """Trusted host action; store rechecks cutoff, dispatch evidence and Worker lease."""
    return store.recover_unused(
        scope, reservation_id, operation_id=operation_id, older_than=older_than
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only budget inspection for trusted local administrators already authorized "
            "to read the entire SQLite ledger file."
        ),
        epilog="For tenant-limited access, use BudgetOperations behind an authorized trusted host.",
    )
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument(
        "--tenant",
        required=True,
        help="tenant filter within the file; does not authenticate",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("account").add_argument("account_id")
    commands.add_parser("reservation").add_argument("reservation_id")
    for command in ("pending", "recovery", "settlements", "verify", "events"):
        page = commands.add_parser(command)
        page.add_argument("--limit", type=int, default=50)
        if command != "events":
            page.add_argument("--after-id")
        if command == "recovery":
            page.add_argument("--older-than", type=datetime.fromisoformat, required=True)
        if command == "settlements":
            page.add_argument("reservation_id")
        if command == "verify":
            page.add_argument("subject", choices=("account", "reservation"))
        if command == "events":
            page.add_argument("--after-sequence", type=int, default=0)
            page.add_argument("--account-id")
            page.add_argument("--reservation-id")
            page.add_argument("--event-type", type=BudgetEventType, choices=list(BudgetEventType))
    arguments = vars(parser.parse_args())
    command = arguments.pop("command")
    try:
        operations = BudgetOperations(
            arguments.pop("database"), BudgetReadScope(arguments.pop("tenant"))
        )
        result = getattr(operations, command)(**arguments)
    except BudgetSchemaError as error:
        print(json.dumps({"error": str(error)}))
        return 2
    except ValueError:
        print(json.dumps({"error": "invalid budget inspection arguments"}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return int(
        command == "verify" and any(item["status"] == "inconsistent" for item in result["findings"])
    )


if __name__ == "__main__":
    raise SystemExit(main())
