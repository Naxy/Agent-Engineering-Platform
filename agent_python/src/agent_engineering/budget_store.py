"""Persistent budget schema and tenant-scoped reads for one SQLite host."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import fields
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from agent_engineering.budget_models import (
    BudgetAccount,
    BudgetAmounts,
    BudgetEvent,
    BudgetEventType,
    BudgetReadScope,
    BudgetReservation,
    BudgetSettlement,
    validate_count,
    validate_id,
)

SCHEMA_VERSION = 2
MAX_PAGE_SIZE = 200
_DIMENSIONS = tuple(field.name for field in fields(BudgetAmounts))
_TABLES = {
    "budget_schema", "budget_accounts", "budget_reservations",
    "budget_reservation_accounts", "budget_settlements", "budget_events",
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


def _catalog(connection: sqlite3.Connection) -> dict[tuple[str, str], str | None]:
    placeholders = ", ".join("?" for _ in _TABLES)
    return {
        (kind, name): definition
        for kind, name, definition in connection.execute(
            f"SELECT type, name, sql FROM main.sqlite_schema WHERE tbl_name IN ({placeholders})",
            sorted(_TABLES),
        )
    }


@lru_cache(maxsize=2)
def _expected_catalog(version: int) -> dict[tuple[str, str], str | None]:
    # Derive the manifest using SQLite so ALTER TABLE formatting and implicit indexes match.
    with closing(sqlite3.connect(":memory:")) as reference:
        for statement in _SCHEMA:
            reference.execute(statement)
        if version == SCHEMA_VERSION:
            reference.execute(_SETTLEMENT_MIGRATION)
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



class BudgetSchemaError(RuntimeError):
    """The database needs a supported, explicit schema migration."""


class BudgetConflictError(ValueError):
    """A budget operation conflicts with persisted identity or evidence."""


class BudgetStore(Protocol):
    def initialize(self) -> int: ...

    def create_account(
        self, scope: BudgetReadScope, account: BudgetAccount, *, operation_id: str,
    ) -> BudgetAccount: ...

    def get_account(self, scope: BudgetReadScope, account_id: str) -> BudgetAccount | None: ...

    def get_snapshot(self, scope: BudgetReadScope, account_id: str) -> BudgetAccount | None: ...

    def get_reservation(
        self, scope: BudgetReadScope, reservation_id: str,
    ) -> BudgetReservation | None: ...

    def get_settlement(
        self, scope: BudgetReadScope, settlement_id: str,
    ) -> BudgetSettlement | None: ...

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


def _page_limit(limit: int) -> None:
    validate_count(limit, minimum=1)
    if limit > MAX_PAGE_SIZE:
        raise ValueError(f"page size cannot exceed {MAX_PAGE_SIZE}")


def _amounts(row: sqlite3.Row, prefix: str) -> dict:
    return {name: row[f"{prefix}_{name}"] for name in _DIMENSIONS}


def _account(row: sqlite3.Row) -> BudgetAccount:
    metadata = (
        "account_id", "tenant_account_id", "kind", "subject_id", "parent_account_id",
        "currency", "scale", "version", "created_at", "updated_at",
    )
    return BudgetAccount.from_dict({
        **{name: row[name] for name in metadata},
        "limits": _amounts(row, "limit"),
        "committed": _amounts(row, "committed"),
        "reserved": _amounts(row, "reserved"),
    })


class SQLiteBudgetStore:
    """File-backed budget ledger. A trusted host authorizes every scope before use."""

    def __init__(self, path: str | Path) -> None:
        if str(path) in ("", ":memory:"):
            raise ValueError("persistent budget requires a database file")
        self._path = Path(path).resolve()
        self.initialize()

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        mode = "rwc" if write else "ro"
        with closing(sqlite3.connect(
            f"{self._path.as_uri()}?mode={mode}", uri=True, timeout=2.0, isolation_level=None,
        )) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA recursive_triggers = ON")
            if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                raise BudgetSchemaError("SQLite foreign keys unavailable")
            # One consistent snapshot even when a read hydrates several records.
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with connection:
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
                if len(row) != 1 or row[0][0] != 1 or row[0][1] not in (1, SCHEMA_VERSION):
                    raise BudgetSchemaError("unsupported budget schema version")
                version = row[0][1]
                _verify_catalog(actual, _expected_catalog(version))
            if version == 1:
                try:
                    connection.execute(_SETTLEMENT_MIGRATION)
                except sqlite3.OperationalError as error:
                    if "CHECK constraint failed" not in str(error):
                        raise
                    raise BudgetSchemaError("invalid settlement evidence") from error
                _verify_catalog(_catalog(connection), _expected_catalog(SCHEMA_VERSION))
                connection.execute("UPDATE budget_schema SET version = ?", (SCHEMA_VERSION,))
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
                    if event[0] == account.account_id and event[1] == "configure":
                        if existing == account:
                            return account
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
            """SELECT a.position, a.account_id, b.parent_account_id
               FROM budget_reservation_accounts a JOIN budget_accounts b
                 ON b.tenant_account_id = a.tenant_account_id AND b.account_id = a.account_id
               WHERE a.tenant_account_id = ? AND a.reservation_id = ?
               ORDER BY a.position""",
            (row["tenant_account_id"], row["reservation_id"]),
        ).fetchall()
        path: list[str] = []
        for position, account_id, parent in accounts:
            if position != len(path) or parent != (path[-1] if path else None):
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
            row = connection.execute(
                """SELECT * FROM budget_settlements
                   WHERE tenant_account_id = ? AND settlement_id = ?""",
                (tenant, settlement_id),
            ).fetchone()
            if row is None:
                return None
            metadata = (
                "settlement_id", "tenant_account_id", "reservation_id",
                "status", "fingerprint", "source", "recorded_at",
            )
            return BudgetSettlement.from_dict({
                **{name: row[name] for name in metadata},
                "actual": _amounts(row, "actual"),
            })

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

    def list_events(
        self, scope: BudgetReadScope, *, after_sequence: int = 0, limit: int = 50,
    ) -> tuple[BudgetEvent, ...]:
        tenant = _scope_id(scope)
        validate_count(after_sequence)
        _page_limit(limit)
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM budget_events WHERE tenant_account_id = ? AND sequence > ?
                   ORDER BY sequence LIMIT ?""",
                (tenant, after_sequence, limit),
            )
            return tuple(BudgetEvent.from_dict(dict(row)) for row in rows)
