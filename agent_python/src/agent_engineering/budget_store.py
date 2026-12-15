"""Persistent budget schema and tenant-scoped reads for one SQLite host."""

from __future__ import annotations

import hashlib
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Literal, Protocol

from agent_engineering.budget_models import (
    MAX_BUDGET_INTEGER,
    BudgetAccount,
    BudgetAmounts,
    BudgetEvent,
    BudgetEventType,
    BudgetReadScope,
    BudgetReason,
    BudgetReservation,
    BudgetScopeKind,
    BudgetSettlement,
    BudgetUsage,
    ReservationState,
    SettlementSource,
    SettlementStatus,
    _fingerprint,
    validate_count,
    validate_id,
)
from agent_engineering.checkpoint import CheckpointLeaseRejected
from agent_engineering.execution import verify_sqlite_worker_lease

SCHEMA_VERSION = 4
MAX_PAGE_SIZE = 200
_DIMENSIONS = tuple(field.name for field in fields(BudgetAmounts))
_TABLES = {
    "budget_schema", "budget_accounts", "budget_reservations",
    "budget_reservation_accounts", "budget_settlements", "budget_events",
    "budget_reservation_rejections", "budget_lifecycle_operations",
}


def _amount_columns(prefix: str, *, optional: bool = False) -> str:
    nullability = "" if optional else " NOT NULL"
    return ", ".join(
        f"{prefix}_{name} INTEGER{nullability} CHECK ({prefix}_{name} >= 0)"
        for name in _DIMENSIONS
    )


_SCHEMA = (
    """CREATE TABLE budget_schema (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        version INTEGER NOT NULL CHECK (version > 0)
    ) STRICT""",
    f"""CREATE TABLE budget_accounts (
        account_id TEXT PRIMARY KEY,
        tenant_account_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('tenant', 'user', 'agent', 'run')),
        subject_id TEXT NOT NULL,
        parent_account_id TEXT,
        parent_kind TEXT GENERATED ALWAYS AS (
            CASE kind WHEN 'user' THEN 'tenant' WHEN 'agent' THEN 'user' WHEN 'run' THEN 'agent' END
        ) STORED,
        currency TEXT NOT NULL CHECK (currency = 'USD'),
        scale INTEGER NOT NULL CHECK (scale = 1000000),
        {_amount_columns("limit", optional=True)},
        {_amount_columns("committed")},
        {_amount_columns("reserved")},
        version INTEGER NOT NULL CHECK (version > 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK ((kind = 'tenant' AND parent_account_id IS NULL AND tenant_account_id = account_id)
               OR (kind <> 'tenant' AND parent_account_id IS NOT NULL
                   AND account_id <> parent_account_id AND account_id <> tenant_account_id)),
        UNIQUE (tenant_account_id, account_id),
        UNIQUE (tenant_account_id, account_id, kind),
        FOREIGN KEY (tenant_account_id, parent_account_id, parent_kind)
            REFERENCES budget_accounts (tenant_account_id, account_id, kind)
    ) STRICT""",
    """CREATE UNIQUE INDEX budget_root_subject ON budget_accounts (subject_id)
       WHERE kind = 'tenant'""",
    """CREATE UNIQUE INDEX budget_child_subject
       ON budget_accounts (tenant_account_id, kind, subject_id) WHERE kind <> 'tenant'""",
    """CREATE TRIGGER budget_account_identity_immutable BEFORE UPDATE OF
       account_id, tenant_account_id, kind, subject_id, parent_account_id, currency, scale
       ON budget_accounts BEGIN SELECT RAISE(ABORT, 'immutable budget account identity'); END""",
    f"""CREATE TABLE budget_reservations (
        reservation_id TEXT PRIMARY KEY,
        tenant_account_id TEXT NOT NULL,
        tenant_kind TEXT GENERATED ALWAYS AS ('tenant') STORED,
        run_id TEXT,
        provider_attempt_id TEXT,
        fingerprint TEXT NOT NULL CHECK (
            length(fingerprint) = 64 AND fingerprint NOT GLOB '*[^0-9a-f]*'
        ),
        state TEXT NOT NULL CHECK (state IN ('reserved', 'settled', 'released', 'outcome_unknown')),
        {_amount_columns("amount")},
        version INTEGER NOT NULL CHECK (version > 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (tenant_account_id, reservation_id),
        FOREIGN KEY (tenant_account_id, tenant_account_id, tenant_kind)
            REFERENCES budget_accounts (tenant_account_id, account_id, kind)
    ) STRICT""",
    """CREATE TABLE budget_reservation_accounts (
        tenant_account_id TEXT NOT NULL,
        reservation_id TEXT NOT NULL,
        position INTEGER NOT NULL CHECK (position BETWEEN 0 AND 3),
        kind TEXT GENERATED ALWAYS AS (
            CASE position WHEN 0 THEN 'tenant' WHEN 1 THEN 'user'
                          WHEN 2 THEN 'agent' WHEN 3 THEN 'run' END
        ) STORED,
        account_id TEXT NOT NULL,
        PRIMARY KEY (reservation_id, position),
        UNIQUE (reservation_id, account_id),
        FOREIGN KEY (tenant_account_id, reservation_id)
            REFERENCES budget_reservations (tenant_account_id, reservation_id),
        FOREIGN KEY (tenant_account_id, account_id, kind)
            REFERENCES budget_accounts (tenant_account_id, account_id, kind)
    ) STRICT""",
    """CREATE INDEX budget_pending_reservations
       ON budget_reservations (tenant_account_id, reservation_id)
       WHERE state IN ('reserved', 'outcome_unknown')""",
    f"""CREATE TABLE budget_settlements (
        settlement_id TEXT PRIMARY KEY,
        tenant_account_id TEXT NOT NULL,
        reservation_id TEXT NOT NULL,
        fingerprint TEXT NOT NULL CHECK (
            length(fingerprint) = 64 AND fingerprint NOT GLOB '*[^0-9a-f]*'
        ),
        status TEXT NOT NULL CHECK (status IN ('complete', 'partial', 'unknown', 'overrun')),
        source TEXT NOT NULL CHECK (source IN ('provider', 'reconciliation')),
        {_amount_columns("actual", optional=True)},
        recorded_at TEXT NOT NULL,
        FOREIGN KEY (tenant_account_id, reservation_id)
            REFERENCES budget_reservations (tenant_account_id, reservation_id)
    ) STRICT""",
    """CREATE INDEX budget_settlements_by_reservation
       ON budget_settlements (tenant_account_id, reservation_id, settlement_id)""",
    """CREATE TABLE budget_events (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE,
        tenant_account_id TEXT NOT NULL,
        account_id TEXT NOT NULL,
        reservation_id TEXT,
        event_type TEXT NOT NULL CHECK (event_type IN (
            'configure', 'reserve', 'reject', 'settle', 'release', 'mark_unknown', 'reconcile'
        )),
        reason TEXT CHECK (reason IN (
            'limit_exceeded', 'insufficient_evidence', 'not_dispatched', 'provider_usage',
            'operator_reconciliation'
        )),
        before_version INTEGER CHECK (before_version > 0),
        after_version INTEGER CHECK (after_version > 0),
        recorded_at TEXT NOT NULL,
        CHECK (after_version >= before_version),
        FOREIGN KEY (tenant_account_id, account_id)
            REFERENCES budget_accounts (tenant_account_id, account_id),
        FOREIGN KEY (tenant_account_id, reservation_id)
            REFERENCES budget_reservations (tenant_account_id, reservation_id)
    ) STRICT""",
    """CREATE INDEX budget_events_cursor ON budget_events (tenant_account_id, sequence)""",
    *(
        f"""CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table}
            BEGIN SELECT RAISE(ABORT, 'immutable budget evidence'); END"""
        for table in ("budget_events", "budget_settlements") for action in ("UPDATE", "DELETE")
    ),
)


_KNOWN_DIMENSIONS = " + ".join(f"(actual_{dimension} IS NOT NULL)" for dimension in _DIMENSIONS)
_SETTLEMENT_MIGRATION = f"""ALTER TABLE budget_settlements
    ADD COLUMN actual_known_dimensions INTEGER
    GENERATED ALWAYS AS ({_KNOWN_DIMENSIONS}) VIRTUAL
    CHECK (
        (status = 'unknown' AND actual_known_dimensions = 0)
        OR (status = 'partial' AND actual_known_dimensions BETWEEN 1 AND {len(_DIMENSIONS) - 1})
        OR (status IN ('complete', 'overrun') AND actual_known_dimensions = {len(_DIMENSIONS)})
    )"""


_RESERVATION_MIGRATION = (
    """ALTER TABLE budget_accounts ADD COLUMN concurrent_limit INTEGER
       CHECK (concurrent_limit >= 0)""",
    """CREATE INDEX budget_reservation_account_lookup
       ON budget_reservation_accounts (tenant_account_id, account_id, reservation_id)""",
    """CREATE TABLE budget_reservation_rejections (
        reservation_id TEXT PRIMARY KEY,
        tenant_account_id TEXT NOT NULL,
        account_id TEXT NOT NULL,
        fingerprint TEXT NOT NULL CHECK (
            length(fingerprint) = 64 AND fingerprint NOT GLOB '*[^0-9a-f]*'
        ),
        dimension TEXT NOT NULL CHECK (
            dimension IN ('model_requests', 'input_tokens', 'output_tokens', 'cost_units',
                          'concurrent')
        ),
        FOREIGN KEY (tenant_account_id, account_id)
            REFERENCES budget_accounts (tenant_account_id, account_id)
    ) STRICT""",
    *(
        f"""CREATE TRIGGER budget_reservation_rejections_no_{action.lower()}
            BEFORE {action} ON budget_reservation_rejections
            BEGIN SELECT RAISE(ABORT, 'immutable budget evidence'); END"""
        for action in ("UPDATE", "DELETE")
    ),
)
_LIFECYCLE_MIGRATION = (
    """ALTER TABLE budget_reservations ADD COLUMN dispatch_tracked INTEGER NOT NULL
       DEFAULT 0 CHECK (dispatch_tracked IN (0, 1))""",
    *(
        f"ALTER TABLE budget_reservations ADD COLUMN hold_{name} INTEGER CHECK (hold_{name} >= 0)"
        for name in _DIMENSIONS
    ),
    """CREATE TABLE budget_lifecycle_operations (
        operation_id TEXT PRIMARY KEY,
        tenant_account_id TEXT NOT NULL,
        reservation_id TEXT NOT NULL,
        action TEXT NOT NULL CHECK (action IN ('dispatch', 'settle', 'release')),
        fingerprint TEXT NOT NULL CHECK (
            length(fingerprint) = 64 AND fingerprint NOT GLOB '*[^0-9a-f]*'
        ),
        FOREIGN KEY (tenant_account_id, reservation_id)
            REFERENCES budget_reservations (tenant_account_id, reservation_id)
    ) STRICT""",
    *(
        f"""CREATE TRIGGER budget_lifecycle_operations_no_{action.lower()}
            BEFORE {action} ON budget_lifecycle_operations
            BEGIN SELECT RAISE(ABORT, 'immutable budget evidence'); END"""
        for action in ("UPDATE", "DELETE")
    ),
    """CREATE TRIGGER budget_reservation_lifecycle BEFORE UPDATE ON budget_reservations
       WHEN NEW.dispatch_tracked <> OLD.dispatch_tracked OR NOT (
           NEW.state = OLD.state OR
           (OLD.state = 'reserved' AND NEW.state = 'outcome_unknown') OR
           (OLD.state = 'reserved' AND OLD.dispatch_tracked = 1 AND NEW.state = 'released') OR
           (OLD.state = 'reserved' AND OLD.dispatch_tracked = 0 AND NEW.state = 'settled') OR
           (OLD.state = 'outcome_unknown' AND NEW.state = 'settled')
       )
       BEGIN SELECT RAISE(ABORT, 'invalid budget lifecycle transition'); END""",
)
_MIGRATIONS = {
    1: (_SETTLEMENT_MIGRATION,), 2: _RESERVATION_MIGRATION, 3: _LIFECYCLE_MIGRATION,
}


def _catalog(connection: sqlite3.Connection) -> dict[tuple[str, str], str | None]:
    placeholders = ", ".join("?" for _ in _TABLES)
    return {
        (kind, name): definition
        for kind, name, definition in connection.execute(
            f"SELECT type, name, sql FROM main.sqlite_schema WHERE tbl_name IN ({placeholders})",
            sorted(_TABLES),
        )
    }


@lru_cache(maxsize=4)
def _expected_catalog(version: int) -> dict[tuple[str, str], str | None]:
    # Derive the manifest using SQLite so ALTER TABLE formatting and implicit indexes match.
    with closing(sqlite3.connect(":memory:")) as reference:
        for statement in _SCHEMA:
            reference.execute(statement)
        for step in range(1, version):
            for statement in _MIGRATIONS[step]:
                reference.execute(statement)
        return _catalog(reference)


def _verify_catalog(
    actual: dict[tuple[str, str], str | None],
    expected: dict[tuple[str, str], str | None],
) -> None:
    for key, definition in expected.items():
        if key not in actual or actual[key] != definition:
            raise BudgetSchemaError(f"budget schema does not match expected {key[0]} {key[1]}")
    if actual.keys() - expected.keys():
        raise BudgetSchemaError("unexpected object attached to a budget table")



_task_budget_guard: ContextVar[tuple[Path, Callable[[], None]] | None] = ContextVar(
    "task_budget_guard", default=None,
)


@contextmanager
def task_budget_lease(database: str | Path, ensure_current: Callable[[], None]) -> Iterator[None]:
    """Bind the existing task lease check to budget transactions on its database."""
    token = _task_budget_guard.set((Path(database).resolve(), ensure_current))
    try:
        yield
    finally:
        _task_budget_guard.reset(token)


class BudgetSchemaError(RuntimeError):
    """The database needs a supported, explicit schema migration."""


class BudgetConflictError(ValueError):
    """A budget operation conflicts with persisted identity or evidence."""


class BudgetReservationRejected(ValueError):
    """A persisted admission decision denied capacity at one authorized account."""

    def __init__(self, account_id: str, dimension: str) -> None:
        self.account_id = account_id
        self.dimension = dimension
        super().__init__(f"budget limit exceeded: {dimension}")


@dataclass(frozen=True, slots=True)
class _ReservationRequest:
    tenant: str
    reservation_id: str
    leaf_account_id: str
    amounts: BudgetAmounts
    run_id: str | None
    provider_attempt_id: str | None


@dataclass(frozen=True, slots=True)
class _LifecycleRequest:
    tenant: str
    reservation_id: str
    operation_id: str
    action: Literal["dispatch", "settle", "release"]
    actual: BudgetUsage | None = None
    source: SettlementSource | None = None
    recovery_before: datetime | None = None

    @property
    def release_evidence(self) -> str:
        if self.recovery_before is None:
            return ":direct"
        cutoff = self.recovery_before.isoformat(timespec="microseconds")
        return ":before:" + cutoff.removesuffix("+00:00") + "Z"

    @property
    def fingerprint(self) -> str:
        recovery = (
            {"recovery_before": self.recovery_before.isoformat()}
            if self.recovery_before is not None else {}
        )
        return _fingerprint(
            self.action, tenant_account_id=self.tenant, reservation_id=self.reservation_id,
            actual=self.actual.to_dict() if self.actual is not None else None,
            source=self.source, **recovery,
        )


@dataclass(frozen=True, slots=True)
class BudgetRecoveryCandidate:
    """A stale reservation and its disposition based on the discovery snapshot."""

    reservation: BudgetReservation
    can_release_unused: bool


def _lifecycle_event_id(operation_id: str, account_id: str) -> str:
    return "lifecycle:" + hashlib.sha256(f"{operation_id}\0{account_id}".encode()).hexdigest()


class BudgetStore(Protocol):
    def initialize(self) -> int: ...

    def create_account(
        self, scope: BudgetReadScope, account: BudgetAccount, *, operation_id: str,
    ) -> BudgetAccount: ...

    def reconfigure_account(
        self, scope: BudgetReadScope, account_id: str, *, expected_version: int,
        limits: BudgetUsage, concurrent_limit: int | None, operation_id: str,
    ) -> BudgetAccount: ...

    def get_latest_account_configuration_id(
        self, scope: BudgetReadScope, account_id: str,
    ) -> str | None: ...

    def reserve(
        self, scope: BudgetReadScope, reservation_id: str, leaf_account_id: str,
        amounts: BudgetAmounts, *, run_id: str | None = None,
        provider_attempt_id: str | None = None,
    ) -> BudgetReservation: ...

    def begin_dispatch(
        self, scope: BudgetReadScope, reservation_id: str, *, operation_id: str,
    ) -> bool: ...

    def release(
        self, scope: BudgetReadScope, reservation_id: str, *, operation_id: str,
    ) -> BudgetReservation: ...

    def settle(
        self, scope: BudgetReadScope, reservation_id: str, actual: BudgetUsage, *,
        operation_id: str, source: SettlementSource = SettlementSource.PROVIDER,
    ) -> BudgetSettlement: ...

    def list_recovery_candidates(
        self, scope: BudgetReadScope, *, older_than: datetime,
        after_id: str | None = None, limit: int = 50,
    ) -> tuple[BudgetRecoveryCandidate, ...]: ...

    def recover_unused(
        self, scope: BudgetReadScope, reservation_id: str, *, operation_id: str,
        older_than: datetime,
    ) -> BudgetReservation: ...

    def get_account(self, scope: BudgetReadScope, account_id: str) -> BudgetAccount | None: ...

    def get_snapshot(self, scope: BudgetReadScope, account_id: str) -> BudgetAccount | None: ...

    def get_reservation(
        self, scope: BudgetReadScope, reservation_id: str,
    ) -> BudgetReservation | None: ...

    def get_settlement(
        self, scope: BudgetReadScope, settlement_id: str,
    ) -> BudgetSettlement | None: ...

    def list_settlements(
        self, scope: BudgetReadScope, reservation_id: str, *, after_id: str | None = None,
        limit: int = 50,
    ) -> tuple[BudgetSettlement, ...]: ...

    def list_pending(
        self, scope: BudgetReadScope, *, after_id: str | None = None, limit: int = 50,
    ) -> tuple[BudgetReservation, ...]: ...

    def list_events(
        self, scope: BudgetReadScope, *, after_sequence: int = 0, limit: int = 50,
    ) -> tuple[BudgetEvent, ...]: ...


def _scope_id(scope: BudgetReadScope) -> str:
    if not isinstance(scope, BudgetReadScope):
        raise ValueError("an authorized budget read scope is required")
    return scope.tenant_account_id


def _recovery_cutoff(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ValueError("recovery cutoff must be a UTC datetime")
    if value > datetime.now(UTC):
        raise ValueError("recovery cutoff cannot be in the future")
    return value.astimezone(UTC)


def _has_worker_lease_registry(connection: sqlite3.Connection) -> bool:
    return connection.execute(
        "SELECT 1 FROM main.sqlite_schema WHERE type = 'table' AND name = 'worker_leases'",
    ).fetchone() is not None


def _page_limit(limit: int) -> None:
    validate_count(limit, minimum=1)
    if limit > MAX_PAGE_SIZE:
        raise ValueError(f"page size cannot exceed {MAX_PAGE_SIZE}")


def _amounts(row: sqlite3.Row, prefix: str) -> dict:
    return {name: row[f"{prefix}_{name}"] for name in _DIMENSIONS}


def _account(row: sqlite3.Row) -> BudgetAccount:
    metadata = (
        "account_id", "tenant_account_id", "kind", "subject_id", "parent_account_id",
        "currency", "scale", "version", "created_at", "updated_at", "concurrent_limit",
    )
    return BudgetAccount.from_dict({
        **{name: row[name] for name in metadata},
        "limits": _amounts(row, "limit"),
        "committed": _amounts(row, "committed"),
        "reserved": _amounts(row, "reserved"),
    })


class SQLiteBudgetStore:
    """File-backed budget ledger. A trusted host authorizes every scope before use."""

    def __init__(self, path: str | Path, *, read_only: bool = False) -> None:
        if str(path) in ("", ":memory:"):
            raise ValueError("persistent budget requires a database file")
        self._path = Path(path).resolve()
        self._read_only = read_only
        if not read_only:
            self.initialize()

    @contextmanager
    def _connection(
        self, *, write: bool = False, timeout: float = 2.0,
    ) -> Iterator[sqlite3.Connection]:
        if write and self._read_only:
            raise BudgetSchemaError("budget store is read-only")
        mode = "rwc" if write else "ro"
        with closing(sqlite3.connect(
            f"{self._path.as_uri()}?mode={mode}", uri=True, timeout=timeout, isolation_level=None,
        )) as connection:
            connection.row_factory = sqlite3.Row
            if self._read_only:
                connection.execute("PRAGMA query_only = ON")
                connection.execute("PRAGMA trusted_schema = OFF")
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA recursive_triggers = ON")
            if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                raise BudgetSchemaError("SQLite foreign keys unavailable")
            # One consistent snapshot even when a read hydrates several records.
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with connection:
                if self._read_only:
                    _verify_catalog(_catalog(connection), _expected_catalog(SCHEMA_VERSION))
                    version = connection.execute(
                        "SELECT singleton, version FROM budget_schema",
                    ).fetchall()
                    if [tuple(row) for row in version] != [(1, SCHEMA_VERSION)]:
                        raise BudgetSchemaError("unsupported budget schema version")
                yield connection

    def initialize(self) -> int:
        if sqlite3.sqlite_version_info < (3, 37, 0):
            raise BudgetSchemaError("persistent budget requires SQLite 3.37+")
        with self._connection(write=True) as connection:
            actual = _catalog(connection)
            metadata = ("table", "budget_schema")
            if metadata not in actual:
                if actual:
                    raise BudgetSchemaError("unversioned budget tables require explicit migration")
                for statement in _SCHEMA:
                    connection.execute(statement)
                connection.execute("INSERT INTO budget_schema VALUES (1, 1)")
                version = 1
            else:
                if actual[metadata] != _expected_catalog(1)[metadata]:
                    raise BudgetSchemaError("invalid budget_schema table definition")
                row = connection.execute("SELECT singleton, version FROM budget_schema").fetchall()
                if len(row) != 1 or row[0][0] != 1 or not 1 <= row[0][1] <= SCHEMA_VERSION:
                    raise BudgetSchemaError("unsupported budget schema version")
                version = row[0][1]
                _verify_catalog(actual, _expected_catalog(version))
            for step in range(version, SCHEMA_VERSION):
                for statement in _MIGRATIONS[step]:
                    try:
                        connection.execute(statement)
                    except sqlite3.OperationalError as error:
                        if step != 1 or "CHECK constraint failed" not in str(error):
                            raise
                        raise BudgetSchemaError("invalid settlement evidence") from error
                _verify_catalog(_catalog(connection), _expected_catalog(step + 1))
                connection.execute("UPDATE budget_schema SET version = ?", (step + 1,))
        return SCHEMA_VERSION


    def create_account(
        self, scope: BudgetReadScope, account: BudgetAccount, *, operation_id: str,
    ) -> BudgetAccount:
        tenant = _scope_id(scope)
        validate_id(operation_id)
        if not isinstance(account, BudgetAccount) or account.tenant_account_id != tenant:
            raise ValueError("account does not match authorized tenant")
        if (
            account.version != 1 or account.committed != BudgetAmounts()
            or account.reserved != BudgetAmounts() or account.updated_at != account.created_at
        ):
            raise ValueError("new accounts must start at version 1 with zero usage")
        values = account.to_dict()
        for key, prefix in (
            ("limits", "limit"), ("committed", "committed"), ("reserved", "reserved"),
        ):
            values.update({f"{prefix}_{name}": value for name, value in values.pop(key).items()})
        columns = ", ".join(values)
        placeholders = ", ".join(f":{key}" for key in values)
        try:
            with self._connection(write=True) as connection:
                event = connection.execute(
                    """SELECT account_id, event_type FROM budget_events
                       WHERE tenant_account_id = ? AND event_id = ?""",
                    (tenant, operation_id),
                ).fetchone()
                if event is not None:
                    existing = self._get_account(connection, tenant, account.account_id)
                    if (
                        event[0] == account.account_id and event[1] == "configure"
                        and existing is not None
                        and replace(
                            existing, committed=BudgetAmounts(), reserved=BudgetAmounts(),
                            version=1, updated_at=existing.created_at,
                        ) == account
                    ):
                        return existing
                    raise BudgetConflictError("account operation conflicts with existing evidence")
                connection.execute(
                    f"INSERT INTO budget_accounts ({columns}) VALUES ({placeholders})", values,
                )
                connection.execute(
                    """INSERT INTO budget_events
                        (event_id, tenant_account_id, account_id, event_type,
                         after_version, recorded_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (operation_id, tenant, account.account_id, BudgetEventType.CONFIGURE,
                     account.version, account.created_at),
                )
        except sqlite3.IntegrityError as error:
            raise BudgetConflictError("account identity or operation conflict") from error
        return account

    def get_latest_account_configuration_id(
        self, scope: BudgetReadScope, account_id: str,
    ) -> str | None:
        tenant = _scope_id(scope)
        validate_id(account_id)
        with self._connection() as connection:
            row = connection.execute(
                """SELECT event_id FROM budget_events
                   WHERE tenant_account_id = ? AND account_id = ? AND event_type = 'configure'
                   ORDER BY sequence DESC LIMIT 1""",
                (tenant, account_id),
            ).fetchone()
        return None if row is None else str(row["event_id"])

    def reconfigure_account(
        self, scope: BudgetReadScope, account_id: str, *, expected_version: int,
        limits: BudgetUsage, concurrent_limit: int | None, operation_id: str,
    ) -> BudgetAccount:
        tenant = _scope_id(scope)
        validate_id(account_id)
        validate_id(operation_id)
        validate_count(expected_version, minimum=1)
        if not isinstance(limits, BudgetUsage):
            raise ValueError("new budget limits must be validated BudgetUsage")
        if concurrent_limit is not None:
            validate_count(concurrent_limit, minimum=1)
        assignments = ", ".join(f"limit_{name} = ?" for name in _DIMENSIONS)
        with self._connection(write=True) as connection:
            prior = connection.execute(
                """SELECT account_id, event_type FROM budget_events
                   WHERE tenant_account_id = ? AND event_id = ?""",
                (tenant, operation_id),
            ).fetchone()
            account = self._get_account(connection, tenant, account_id)
            if account is None or account.kind is not BudgetScopeKind.TENANT:
                raise BudgetConflictError(
                    "only an existing tenant root account can be reconfigured"
                )
            if prior is not None:
                latest = connection.execute(
                    """SELECT event_id FROM budget_events
                       WHERE tenant_account_id = ? AND account_id = ? AND event_type = 'configure'
                       ORDER BY sequence DESC LIMIT 1""",
                    (tenant, account_id),
                ).fetchone()
                if (
                    prior["account_id"] == account_id
                    and prior["event_type"] == "configure"
                    and latest is not None and latest["event_id"] == operation_id
                    and account.limits == limits
                    and account.concurrent_limit == concurrent_limit
                ):
                    return account
                raise BudgetConflictError("policy operation ID conflicts with durable evidence")
            if account.version != expected_version:
                raise BudgetConflictError("tenant budget policy version changed")
            active = connection.execute(
                """SELECT COUNT(*) FROM budget_reservation_accounts a
                   JOIN budget_reservations r USING (tenant_account_id, reservation_id)
                   WHERE a.tenant_account_id = ? AND a.account_id = ?
                     AND r.state IN ('reserved', 'outcome_unknown')""",
                (tenant, account_id),
            ).fetchone()[0]
            if active:
                raise BudgetConflictError("cannot change policy while reservations are pending")
            for name, limit in limits.to_dict().items():
                used = getattr(account.committed, name) + getattr(account.reserved, name)
                if limit is not None and used > limit:
                    raise BudgetConflictError("new policy limit is below already committed usage")
            next_version = account.version + 1
            validate_count(next_version, minimum=1)
            timestamp = max(
                datetime.now(UTC), datetime.fromisoformat(account.updated_at)
            ).isoformat()
            values = [getattr(limits, name) for name in _DIMENSIONS]
            updated_rows = connection.execute(
                f"""UPDATE budget_accounts SET {assignments}, concurrent_limit = ?,
                    version = ?, updated_at = ?
                    WHERE tenant_account_id = ? AND account_id = ? AND version = ?""",
                (*values, concurrent_limit, next_version, timestamp,
                 tenant, account_id, expected_version),
            )
            if updated_rows.rowcount != 1:
                raise BudgetConflictError("tenant budget policy changed during reconfiguration")
            connection.execute(
                """INSERT INTO budget_events
                   (event_id, tenant_account_id, account_id, event_type,
                    before_version, after_version, recorded_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (operation_id, tenant, account_id, BudgetEventType.CONFIGURE,
                 expected_version, next_version, timestamp),
            )
            updated = self._get_account(connection, tenant, account_id)
            if updated is None:
                raise BudgetSchemaError("reconfigured tenant account disappeared")
            return updated

    def reserve(
        self, scope: BudgetReadScope, reservation_id: str, leaf_account_id: str,
        amounts: BudgetAmounts, *, run_id: str | None = None,
        provider_attempt_id: str | None = None,
    ) -> BudgetReservation:
        tenant = _scope_id(scope)
        for identifier in (reservation_id, leaf_account_id):
            validate_id(identifier)
        for identifier in (run_id, provider_attempt_id):
            if identifier is not None:
                validate_id(identifier)
        if not isinstance(amounts, BudgetAmounts) or amounts.model_requests != 1:
            raise ValueError("a reservation represents exactly one model request")
        request = _ReservationRequest(
            tenant, reservation_id, leaf_account_id, amounts, run_id, provider_attempt_id,
        )
        for attempt in range(3):
            try:
                outcome = self._reserve_once(request)
            except sqlite3.OperationalError as error:
                code = getattr(error, "sqlite_errorcode", 0) & 0xFF
                if attempt == 2 or code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                time.sleep(0.02 * (attempt + 1))
            else:
                if isinstance(outcome, BudgetReservationRejected):
                    raise outcome
                return outcome
        raise AssertionError("reservation retry loop exhausted")

    def _account_path(
        self, connection: sqlite3.Connection, request: _ReservationRequest,
    ) -> tuple[BudgetAccount, ...]:
        leaf = self._get_account(connection, request.tenant, request.leaf_account_id)
        if leaf is None or (
            request.run_id is not None
            and (leaf.kind != "run" or leaf.subject_id != request.run_id)
        ):
            raise BudgetConflictError("invalid reservation scope")
        path = [leaf]
        while path[-1].parent_account_id is not None:
            parent = self._get_account(connection, request.tenant, path[-1].parent_account_id)
            if parent is None or len(path) == 4:
                raise BudgetSchemaError("invalid stored account hierarchy")
            path.append(parent)
        return tuple(reversed(path))

    def begin_dispatch(
        self, scope: BudgetReadScope, reservation_id: str, *, operation_id: str,
    ) -> bool:
        """Persist dispatch intent; only a newly recorded intent permits a call."""
        result = self._lifecycle(
            _LifecycleRequest(_scope_id(scope), reservation_id, operation_id, "dispatch"),
        )
        assert isinstance(result, bool)
        return result

    def release(
        self, scope: BudgetReadScope, reservation_id: str, *, operation_id: str,
    ) -> BudgetReservation:
        result = self._lifecycle(
            _LifecycleRequest(_scope_id(scope), reservation_id, operation_id, "release"),
        )
        assert isinstance(result, BudgetReservation)
        return result

    def settle(
        self, scope: BudgetReadScope, reservation_id: str, actual: BudgetUsage, *,
        operation_id: str, source: SettlementSource = SettlementSource.PROVIDER,
    ) -> BudgetSettlement:
        if not isinstance(actual, BudgetUsage) or not isinstance(source, SettlementSource):
            raise ValueError("invalid settlement evidence")
        result = self._lifecycle(
            _LifecycleRequest(
                _scope_id(scope), reservation_id, operation_id, "settle", actual, source,
            ),
        )
        assert isinstance(result, BudgetSettlement)
        return result

    def recover_unused(
        self, scope: BudgetReadScope, reservation_id: str, *, operation_id: str,
        older_than: datetime,
    ) -> BudgetReservation:
        """Recover a stale unused hold after rechecking durable dispatch and lease evidence."""
        result = self._lifecycle(
            _LifecycleRequest(
                _scope_id(scope), reservation_id, operation_id, "release",
                recovery_before=_recovery_cutoff(older_than),
            ),
        )
        assert isinstance(result, BudgetReservation)
        return result

    def _lifecycle(
        self, request: _LifecycleRequest,
    ) -> BudgetReservation | BudgetSettlement | bool:
        validate_id(request.operation_id)
        validate_id(request.reservation_id)
        with self._connection(write=True) as connection:
            row = connection.execute(
                """SELECT * FROM budget_reservations
                   WHERE tenant_account_id = ? AND reservation_id = ?""",
                (request.tenant, request.reservation_id),
            ).fetchone()
            if row is None:
                raise BudgetConflictError("reservation unavailable")
            record = self._reservation(connection, row)
            self._check_lifecycle_lease(
                connection, record, request.source, recovery=request.recovery_before is not None,
            )
            prior = connection.execute(
                "SELECT fingerprint FROM budget_lifecycle_operations WHERE operation_id = ?",
                (request.operation_id,),
            ).fetchone()
            if prior is not None:
                if prior["fingerprint"] != request.fingerprint:
                    raise BudgetConflictError("lifecycle operation ID conflicts with evidence")
                if request.action == "dispatch":
                    return False
                if request.action == "release":
                    return record
                evidence = self._get_settlement(connection, request.tenant, request.operation_id)
                if evidence is None:
                    raise BudgetSchemaError("missing settlement evidence for operation")
                return evidence

            last_update = datetime.fromisoformat(record.updated_at)
            if request.recovery_before is not None and last_update >= request.recovery_before:
                raise BudgetConflictError("reservation has not reached the recovery cutoff")
            recorded_at = max(datetime.now(UTC), last_update)
            updated = self._apply_lifecycle(connection, row, record, request, recorded_at)
            connection.execute(
                """INSERT INTO budget_lifecycle_operations
                   (operation_id, tenant_account_id, reservation_id, action, fingerprint)
                   VALUES (?, ?, ?, ?, ?)""",
                (request.operation_id, request.tenant, request.reservation_id,
                 request.action, request.fingerprint),
            )
            return updated

    def _check_lifecycle_lease(
        self, connection: sqlite3.Connection, record: BudgetReservation,
        source: SettlementSource | None, *, recovery: bool = False,
    ) -> None:
        self._check_task_budget_lease()
        if recovery and record.run_id is not None and not _has_worker_lease_registry(connection):
            raise CheckpointLeaseRejected("recovery requires the same-database Worker lease store")
        if verify_sqlite_worker_lease(connection, self._path, record.run_id):
            return
        if record.run_id is None:
            return
        if not recovery and source is not SettlementSource.RECONCILIATION:
            raise CheckpointLeaseRejected("a current Worker lease is required")
        if _has_worker_lease_registry(connection) and connection.execute(
            "SELECT 1 FROM worker_leases WHERE run_id = ? AND expires_at > ?",
            (record.run_id, time.time()),
        ).fetchone():
            raise CheckpointLeaseRejected("a Worker still holds the run lease")

    def _apply_lifecycle(
        self, connection: sqlite3.Connection, row: sqlite3.Row, record: BudgetReservation,
        request: _LifecycleRequest, recorded_at: datetime,
    ) -> BudgetReservation | BudgetSettlement | bool:
        timestamp = recorded_at.isoformat()
        if request.action == "dispatch":
            if not row["dispatch_tracked"] or record.state is not ReservationState.RESERVED:
                raise BudgetConflictError("reservation does not permit a new dispatch")
            updated = self._write_lifecycle_state(
                connection, record, ReservationState.OUTCOME_UNKNOWN, timestamp,
            )
            self._lifecycle_event(
                connection, request, record.account_ids[-1], BudgetEventType.MARK_UNKNOWN,
                BudgetReason.INSUFFICIENT_EVIDENCE, record.version, updated.version, timestamp,
            )
            return True

        held = tuple(
            getattr(record.amounts, key) if row[f"hold_{key}"] is None else row[f"hold_{key}"]
            for key in _DIMENSIONS
        )
        if request.action == "release":
            if not row["dispatch_tracked"] or record.state is not ReservationState.RESERVED:
                raise BudgetConflictError("release requires an unused dispatch-tracked reservation")
            self._change_projection(
                connection, record, request, held, BudgetAmounts(), BudgetAmounts(),
                recorded_at, BudgetEventType.RELEASE, BudgetReason.NOT_DISPATCHED,
            )
            return self._write_lifecycle_state(
                connection, record, ReservationState.RELEASED, timestamp,
            )

        legacy = not row["dispatch_tracked"] and request.source is SettlementSource.RECONCILIATION
        if record.state is not ReservationState.OUTCOME_UNKNOWN and not (
            legacy and record.state is ReservationState.RESERVED
        ):
            raise BudgetConflictError("settlement requires dispatch or legacy reconciliation")
        return self._record_settlement(connection, record, request, held, recorded_at)

    def _record_settlement(
        self, connection: sqlite3.Connection, record: BudgetReservation,
        request: _LifecycleRequest, held: tuple[int, ...], recorded_at: datetime,
    ) -> BudgetSettlement:
        assert request.actual is not None and request.source is not None
        actual = tuple(getattr(request.actual, key) for key in _DIMENSIONS)
        missing = actual.count(None)
        timestamp = recorded_at.isoformat()
        if missing:
            status = SettlementStatus.UNKNOWN if missing == len(_DIMENSIONS) else (
                SettlementStatus.PARTIAL
            )
            remaining = BudgetAmounts(*(
                old if known is None else max(old, known)
                for old, known in zip(held, actual, strict=True)
            ))
            committed = BudgetAmounts()
            state = ReservationState.OUTCOME_UNKNOWN
            kind, reason = BudgetEventType.MARK_UNKNOWN, BudgetReason.INSUFFICIENT_EVIDENCE
        else:
            maxima = ", ".join(f"MAX(actual_{key})" for key in _DIMENSIONS)
            previous = connection.execute(
                f"""SELECT {maxima} FROM budget_settlements
                    WHERE tenant_account_id = ? AND reservation_id = ?""",
                (record.tenant_account_id, record.reservation_id),
            ).fetchone()
            if any(
                observed is not None and known < observed
                for known, observed in zip(actual, previous, strict=True)
            ):
                raise BudgetConflictError("settlement contradicts recorded usage evidence")
            overrun = any(
                known > getattr(record.amounts, key)
                for known, key in zip(actual, _DIMENSIONS, strict=True)
            )
            status = SettlementStatus.OVERRUN if overrun else SettlementStatus.COMPLETE
            remaining = BudgetAmounts()
            committed = BudgetAmounts(*actual)
            state = ReservationState.SETTLED
            kind, reason = (
                (BudgetEventType.RECONCILE, BudgetReason.OPERATOR_RECONCILIATION)
                if request.source is SettlementSource.RECONCILIATION
                else (BudgetEventType.SETTLE, BudgetReason.PROVIDER_USAGE)
            )
        fingerprint = BudgetSettlement.settlement_fingerprint(
            tenant_account_id=request.tenant, reservation_id=record.reservation_id,
            actual=request.actual, status=status, source=request.source,
        )
        settlement = BudgetSettlement(
            request.operation_id, request.tenant, record.reservation_id, request.actual,
            status, fingerprint, request.source, timestamp,
        )
        self._change_projection(
            connection, record, request, held, remaining, committed, recorded_at, kind, reason,
        )
        hold_columns = ", ".join(f"hold_{key} = ?" for key in _DIMENSIONS)
        connection.execute(
            f"""UPDATE budget_reservations SET {hold_columns}
                WHERE tenant_account_id = ? AND reservation_id = ?""",
            (*(getattr(remaining, key) for key in _DIMENSIONS),
             record.tenant_account_id, record.reservation_id),
        )
        self._write_lifecycle_state(connection, record, state, timestamp)
        connection.execute(
            """INSERT INTO budget_settlements (
                   settlement_id, tenant_account_id, reservation_id, fingerprint, status, source,
                   actual_model_requests, actual_input_tokens, actual_output_tokens,
                   actual_cost_units, recorded_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (settlement.settlement_id, request.tenant, record.reservation_id, fingerprint,
             status, request.source, *actual, timestamp),
        )
        return settlement

    def _change_projection(
        self, connection: sqlite3.Connection, record: BudgetReservation,
        request: _LifecycleRequest, held: tuple[int, ...], remaining: BudgetAmounts,
        committed: BudgetAmounts, recorded_at: datetime, kind: BudgetEventType,
        reason: BudgetReason,
    ) -> None:
        assignments = ", ".join(
            f"{prefix}_{key} = ?" for prefix in ("reserved", "committed") for key in _DIMENSIONS
        )
        for account_id in record.account_ids:
            account = self._get_account(connection, request.tenant, account_id)
            if account is None:
                raise BudgetSchemaError("reservation account unavailable")
            reserved_values = []
            committed_values = []
            for key, hold in zip(_DIMENSIONS, held, strict=True):
                unallocated = getattr(account.reserved, key) - hold
                if unallocated < 0:
                    raise BudgetSchemaError("reservation hold exceeds account projection")
                reserved = unallocated + getattr(remaining, key)
                used = getattr(account.committed, key) + getattr(committed, key)
                validate_count(reserved + used)
                reserved_values.append(reserved)
                committed_values.append(used)
            next_version = account.version + 1
            validate_count(next_version)
            timestamp = max(recorded_at, datetime.fromisoformat(account.updated_at)).isoformat()
            connection.execute(
                f"""UPDATE budget_accounts SET {assignments}, version = ?, updated_at = ?
                    WHERE tenant_account_id = ? AND account_id = ?""",
                (*reserved_values, *committed_values, next_version, timestamp,
                 request.tenant, account_id),
            )
            self._lifecycle_event(
                connection, request, account_id, kind, reason,
                account.version, next_version, timestamp,
            )

    @staticmethod
    def _write_lifecycle_state(
        connection: sqlite3.Connection, record: BudgetReservation, state: ReservationState,
        timestamp: str,
    ) -> BudgetReservation:
        updated = replace(record, state=state, version=record.version + 1, updated_at=timestamp)
        connection.execute(
            """UPDATE budget_reservations SET state = ?, version = ?, updated_at = ?
               WHERE tenant_account_id = ? AND reservation_id = ?""",
            (state, updated.version, timestamp, record.tenant_account_id, record.reservation_id),
        )
        return updated

    @staticmethod
    def _lifecycle_event(
        connection: sqlite3.Connection, request: _LifecycleRequest, account_id: str,
        kind: BudgetEventType, reason: BudgetReason, before: int, after: int, timestamp: str,
    ) -> None:
        event_id = _lifecycle_event_id(request.operation_id, account_id)
        if request.action == "release":
            event_id += request.release_evidence
        connection.execute(
            """INSERT INTO budget_events (
                   event_id, tenant_account_id, account_id, reservation_id, event_type,
                   reason, before_version, after_version, recorded_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (event_id, request.tenant, account_id, request.reservation_id, kind, reason,
             before, after, timestamp),
        )

    def _check_task_budget_lease(self) -> None:
        guard = _task_budget_guard.get()
        if guard is not None:
            path, ensure_current = guard
            if path != self._path:
                raise CheckpointLeaseRejected("task and budget leases require the same database")
            ensure_current()

    def _reserve_once(
        self, request: _ReservationRequest,
    ) -> BudgetReservation | BudgetReservationRejected:
        with self._connection(write=True, timeout=0.5) as connection:
            self._check_task_budget_lease()
            verify_sqlite_worker_lease(connection, self._path, request.run_id)
            path = self._account_path(connection, request)
            account_ids = tuple(account.account_id for account in path)
            fingerprint = BudgetReservation.request_fingerprint(
                tenant_account_id=request.tenant, account_ids=account_ids, amounts=request.amounts,
                run_id=request.run_id, provider_attempt_id=request.provider_attempt_id,
            )
            existing = connection.execute(
                "SELECT * FROM budget_reservations WHERE reservation_id = ?",
                (request.reservation_id,),
            ).fetchone()
            rejected = connection.execute(
                "SELECT * FROM budget_reservation_rejections WHERE reservation_id = ?",
                (request.reservation_id,),
            ).fetchone()
            if existing is not None and rejected is not None:
                raise BudgetSchemaError("conflicting stored reservation evidence")
            evidence = existing if existing is not None else rejected
            if evidence is not None:
                if evidence["tenant_account_id"] != request.tenant or (
                    evidence["fingerprint"] != fingerprint
                ):
                    raise BudgetConflictError("reservation ID conflicts with existing evidence")
                if existing is not None:
                    return self._reservation(connection, existing)
                return BudgetReservationRejected(evidence["account_id"], evidence["dimension"])

            recorded_at = datetime.now(UTC)
            for account in path:
                dimension = self._rejection_dimension(connection, account, request.amounts)
                if dimension is not None:
                    connection.execute(
                        """INSERT INTO budget_reservation_rejections
                           (reservation_id, tenant_account_id, account_id, fingerprint, dimension)
                           VALUES (?, ?, ?, ?, ?)""",
                        (request.reservation_id, request.tenant, account.account_id,
                         fingerprint, dimension),
                    )
                    self._reservation_event(
                        connection, request, account, recorded_at.isoformat(), rejected=True,
                    )
                    return BudgetReservationRejected(account.account_id, dimension)

            timestamp = recorded_at.isoformat()
            record = BudgetReservation(
                request.reservation_id, request.tenant, account_ids, request.amounts, fingerprint,
                ReservationState.RESERVED, timestamp, timestamp, run_id=request.run_id,
                provider_attempt_id=request.provider_attempt_id,
            )
            self._insert_reservation(connection, request, record, path, recorded_at)
            return record

    @staticmethod
    def _rejection_dimension(
        connection: sqlite3.Connection, account: BudgetAccount, amounts: BudgetAmounts,
    ) -> str | None:
        for dimension in _DIMENSIONS:
            total = (
                getattr(account.committed, dimension) + getattr(account.reserved, dimension)
                + getattr(amounts, dimension)
            )
            limit = getattr(account.limits, dimension)
            if total > (MAX_BUDGET_INTEGER if limit is None else limit):
                return dimension
        if account.concurrent_limit is not None:
            in_use = connection.execute(
                """SELECT COUNT(*) FROM budget_reservation_accounts a
                   JOIN budget_reservations r ON r.tenant_account_id = a.tenant_account_id
                    AND r.reservation_id = a.reservation_id
                   WHERE a.tenant_account_id = ? AND a.account_id = ?
                     AND r.state IN ('reserved', 'outcome_unknown')""",
                (account.tenant_account_id, account.account_id),
            ).fetchone()[0]
            if in_use >= account.concurrent_limit:
                return "concurrent"
        return None

    @staticmethod
    def _reservation_event(
        connection: sqlite3.Connection, request: _ReservationRequest, account: BudgetAccount,
        timestamp: str, *, rejected: bool,
    ) -> None:
        kind = BudgetEventType.REJECT if rejected else BudgetEventType.RESERVE
        key = f"budget:{kind}\0{request.reservation_id}\0{account.account_id}"
        event_id = "budget:" + hashlib.sha256(key.encode()).hexdigest()
        connection.execute(
            """INSERT INTO budget_events
               (event_id, tenant_account_id, account_id, reservation_id, event_type,
                reason, before_version, after_version, recorded_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (event_id, request.tenant, account.account_id,
             None if rejected else request.reservation_id, kind,
             BudgetReason.LIMIT_EXCEEDED if rejected else None,
             account.version, account.version + (not rejected), timestamp),
        )

    def _insert_reservation(
        self, connection: sqlite3.Connection, request: _ReservationRequest,
        record: BudgetReservation, path: tuple[BudgetAccount, ...], recorded_at: datetime,
    ) -> None:
        amounts = tuple(getattr(record.amounts, name) for name in _DIMENSIONS)
        connection.execute(
            """INSERT INTO budget_reservations (
                   reservation_id, tenant_account_id, run_id, provider_attempt_id, fingerprint,
                   state, amount_model_requests, amount_input_tokens, amount_output_tokens,
                   amount_cost_units, version, created_at, updated_at, dispatch_tracked
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
            (record.reservation_id, record.tenant_account_id, record.run_id,
             record.provider_attempt_id, record.fingerprint, record.state,
             *amounts, record.version, record.created_at, record.updated_at),
        )
        increments = ", ".join(f"reserved_{name} = reserved_{name} + ?" for name in _DIMENSIONS)
        for position, account in enumerate(path):
            validate_count(account.version + 1, minimum=1)
            updated_at = max(recorded_at, datetime.fromisoformat(account.updated_at)).isoformat()
            connection.execute(
                """INSERT INTO budget_reservation_accounts
                   (tenant_account_id, reservation_id, position, account_id) VALUES (?, ?, ?, ?)""",
                (request.tenant, request.reservation_id, position, account.account_id),
            )
            connection.execute(
                f"""UPDATE budget_accounts SET {increments}, version = version + 1, updated_at = ?
                    WHERE tenant_account_id = ? AND account_id = ?""",
                (*amounts, updated_at, request.tenant, account.account_id),
            )
            self._reservation_event(connection, request, account, updated_at, rejected=False)

    @staticmethod
    def _get_account(
        connection: sqlite3.Connection, tenant: str, account_id: str,
    ) -> BudgetAccount | None:
        row = connection.execute(
            "SELECT * FROM budget_accounts WHERE tenant_account_id = ? AND account_id = ?",
            (tenant, account_id),
        ).fetchone()
        return _account(row) if row is not None else None

    def get_account(self, scope: BudgetReadScope, account_id: str) -> BudgetAccount | None:
        tenant = _scope_id(scope)
        validate_id(account_id)
        with self._connection() as connection:
            return self._get_account(connection, tenant, account_id)

    def get_snapshot(self, scope: BudgetReadScope, account_id: str) -> BudgetAccount | None:
        """Return limits and the committed/reserved projection from one snapshot."""
        return self.get_account(scope, account_id)

    @staticmethod
    def _reservation(connection: sqlite3.Connection, row: sqlite3.Row) -> BudgetReservation:
        accounts = connection.execute(
            """SELECT a.position, b.account_id, b.parent_account_id
               FROM budget_reservation_accounts a LEFT JOIN budget_accounts b
                 ON b.tenant_account_id = a.tenant_account_id AND b.account_id = a.account_id
                   AND b.kind = a.kind
               WHERE a.tenant_account_id = ? AND a.reservation_id = ?
               ORDER BY a.position""",
            (row["tenant_account_id"], row["reservation_id"]),
        ).fetchall()
        path: list[str] = []
        for position, account_id, parent in accounts:
            expected_parent = path[-1] if path else None
            if account_id is None or position != len(path) or parent != expected_parent:
                raise BudgetSchemaError("invalid stored reservation account hierarchy")
            path.append(account_id)
        metadata = (
            "reservation_id", "tenant_account_id", "state", "fingerprint", "run_id",
            "provider_attempt_id", "version", "created_at", "updated_at",
        )
        return BudgetReservation.from_dict({
            **{name: row[name] for name in metadata},
            "account_ids": path,
            "amounts": _amounts(row, "amount"),
        })

    def get_reservation(
        self, scope: BudgetReadScope, reservation_id: str,
    ) -> BudgetReservation | None:
        tenant = _scope_id(scope)
        validate_id(reservation_id)
        with self._connection() as connection:
            row = connection.execute(
                """SELECT * FROM budget_reservations
                   WHERE tenant_account_id = ? AND reservation_id = ?""",
                (tenant, reservation_id),
            ).fetchone()
            return self._reservation(connection, row) if row is not None else None

    def get_settlement(
        self, scope: BudgetReadScope, settlement_id: str,
    ) -> BudgetSettlement | None:
        tenant = _scope_id(scope)
        validate_id(settlement_id)
        with self._connection() as connection:
            return self._get_settlement(connection, tenant, settlement_id)

    @staticmethod
    def _get_settlement(
        connection: sqlite3.Connection, tenant: str, settlement_id: str,
    ) -> BudgetSettlement | None:
        row = connection.execute(
            """SELECT * FROM budget_settlements
               WHERE tenant_account_id = ? AND settlement_id = ?""",
            (tenant, settlement_id),
        ).fetchone()
        return SQLiteBudgetStore._settlement(row) if row is not None else None

    @staticmethod
    def _settlement(row: sqlite3.Row) -> BudgetSettlement:
        metadata = (
            "settlement_id", "tenant_account_id", "reservation_id",
            "status", "fingerprint", "source", "recorded_at",
        )
        return BudgetSettlement.from_dict({
            **{name: row[name] for name in metadata},
            "actual": _amounts(row, "actual"),
        })

    def list_settlements(
        self, scope: BudgetReadScope, reservation_id: str, *, after_id: str | None = None,
        limit: int = 50,
    ) -> tuple[BudgetSettlement, ...]:
        tenant = _scope_id(scope)
        validate_id(reservation_id)
        if after_id is not None:
            validate_id(after_id)
        _page_limit(limit)
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM budget_settlements
                   WHERE tenant_account_id = ? AND reservation_id = ? AND settlement_id > ?
                     AND EXISTS (SELECT 1 FROM budget_reservations r
                       WHERE r.tenant_account_id = budget_settlements.tenant_account_id
                         AND r.reservation_id = budget_settlements.reservation_id)
                   ORDER BY settlement_id LIMIT ?""",
                (tenant, reservation_id, after_id or "", limit),
            )
            return tuple(self._settlement(row) for row in rows)

    def list_pending(
        self, scope: BudgetReadScope, *, after_id: str | None = None, limit: int = 50,
    ) -> tuple[BudgetReservation, ...]:
        tenant = _scope_id(scope)
        if after_id is not None:
            validate_id(after_id)
        _page_limit(limit)
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM budget_reservations WHERE tenant_account_id = ?
                   AND state IN ('reserved', 'outcome_unknown') AND reservation_id > ?
                   ORDER BY reservation_id LIMIT ?""",
                (tenant, after_id or "", limit),
            )
            return tuple(self._reservation(connection, row) for row in rows)

    def list_recovery_candidates(
        self, scope: BudgetReadScope, *, older_than: datetime,
        after_id: str | None = None, limit: int = 50,
    ) -> tuple[BudgetRecoveryCandidate, ...]:
        tenant = _scope_id(scope)
        cutoff = _recovery_cutoff(older_than)
        if after_id is not None:
            validate_id(after_id)
        _page_limit(limit)
        with self._connection() as connection:
            lease_filter = "r.run_id IS NULL"
            parameters = [tenant, after_id or "", cutoff.isoformat()]
            if _has_worker_lease_registry(connection):
                lease_filter = """NOT EXISTS (
                    SELECT 1 FROM worker_leases w WHERE w.run_id = r.run_id AND w.expires_at > ?
                )"""
                parameters.append(time.time())
            parameters.append(limit)
            rows = connection.execute(
                f"""SELECT r.* FROM budget_reservations r WHERE r.tenant_account_id = ?
                    AND r.state IN ('reserved', 'outcome_unknown') AND r.reservation_id > ?
                    AND julianday(r.updated_at) < julianday(?) AND ({lease_filter})
                    ORDER BY r.reservation_id LIMIT ?""",
                parameters,
            )
            return tuple(
                BudgetRecoveryCandidate(
                    self._reservation(connection, row),
                    row["state"] == ReservationState.RESERVED and bool(row["dispatch_tracked"]),
                )
                for row in rows
            )

    def list_events(
        self, scope: BudgetReadScope, *, after_sequence: int = 0, limit: int = 50,
        account_id: str | None = None, reservation_id: str | None = None,
        event_type: BudgetEventType | None = None,
    ) -> tuple[BudgetEvent, ...]:
        tenant = _scope_id(scope)
        validate_count(after_sequence)
        _page_limit(limit)
        conditions = ["tenant_account_id = ?", "sequence > ?"]
        if self._read_only:
            conditions.extend((
                """EXISTS (SELECT 1 FROM budget_accounts a
                   WHERE a.tenant_account_id = budget_events.tenant_account_id
                     AND a.account_id = budget_events.account_id)""",
                """(reservation_id IS NULL OR EXISTS (SELECT 1 FROM budget_reservations r
                   WHERE r.tenant_account_id = budget_events.tenant_account_id
                     AND r.reservation_id = budget_events.reservation_id))""",
            ))
        parameters = [tenant, after_sequence]
        for column, value in (("account_id", account_id), ("reservation_id", reservation_id)):
            if value is not None:
                validate_id(value)
                conditions.append(f"{column} = ?")
                parameters.append(value)
        if event_type is not None:
            if not isinstance(event_type, BudgetEventType):
                raise ValueError("invalid budget event type")
            conditions.append("event_type = ?")
            parameters.append(event_type)
        parameters.append(limit)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT * FROM budget_events WHERE {' AND '.join(conditions)}
                    ORDER BY sequence LIMIT ?""",
                parameters,
            )
            return tuple(BudgetEvent.from_dict(dict(row)) for row in rows)
