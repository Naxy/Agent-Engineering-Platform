import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace

import pytest

from agent_engineering.budget_models import (
    BudgetAccount,
    BudgetAmounts,
    BudgetEventType,
    BudgetReadScope,
    BudgetReservation,
    BudgetScopeKind,
    BudgetSettlement,
    BudgetUsage,
    ReservationState,
    SettlementSource,
    SettlementStatus,
)
from agent_engineering.budget_store import (
    SCHEMA_VERSION,
    BudgetConflictError,
    BudgetSchemaError,
    SQLiteBudgetStore,
)

NOW = "2026-12-06T00:00:00+00:00"
TENANT = BudgetReadScope("t")
OTHER = BudgetReadScope("other")


def account(account_id="t", *, scope=TENANT, kind=BudgetScopeKind.TENANT, parent=None):
    return BudgetAccount(
        account_id, scope.tenant_account_id, kind, "subject", parent,
        BudgetUsage(cost_units=123), BudgetAmounts(), BudgetAmounts(), NOW, NOW,
    )


def test_bootstrap_is_atomic_idempotent_and_scoped(tmp_path):
    path = tmp_path / "state #1.sqlite"
    store = SQLiteBudgetStore(path)
    root = account()
    assert store.create_account(TENANT, root, operation_id="opening") == root
    assert store.create_account(TENANT, root, operation_id="opening") == root
    assert store.get_account(OTHER, "t") is None
    with pytest.raises(BudgetConflictError):
        store.create_account(TENANT, replace(root, limits=BudgetUsage()), operation_id="opening")
    with pytest.raises(BudgetConflictError):
        store.create_account(TENANT, root, operation_id="different-opening")
    with pytest.raises(ValueError, match="zero usage"):
        store.create_account(
            TENANT, replace(root, committed=BudgetAmounts(1)), operation_id="nonzero",
        )
    with pytest.raises(ValueError, match="authorized tenant"):
        store.create_account(OTHER, root, operation_id="wrong-tenant")
    reopened = SQLiteBudgetStore(path)
    assert reopened.initialize() == SCHEMA_VERSION
    assert reopened.get_snapshot(TENANT, "t") == root
    event, = reopened.list_events(TENANT)
    assert (event.event_id, event.event_type, event.after_version) == (
        "opening", BudgetEventType.CONFIGURE, 1,
    )


def test_constraints_and_audit_are_enforced_in_database(tmp_path):
    path = tmp_path / "budget.sqlite"
    store = SQLiteBudgetStore(path)
    store.create_account(TENANT, account(), operation_id="opening")
    other_root = replace(account("other", scope=OTHER), subject_id="other-subject")
    with pytest.raises(BudgetConflictError):
        store.create_account(OTHER, account("other", scope=OTHER), operation_id="duplicate-root")
    with pytest.raises(BudgetConflictError):
        store.create_account(OTHER, other_root, operation_id="opening")
    assert store.get_account(OTHER, "other") is None  # event conflict rolled back the account
    store.create_account(OTHER, other_root, operation_id="other-opening")
    child = account("u", kind=BudgetScopeKind.USER, parent="t")
    store.create_account(TENANT, child, operation_id="user-opening")
    for invalid in (
        replace(child, account_id="duplicate-user"),
        replace(child, account_id="foreign-user", parent_account_id="other"),
        replace(child, kind=BudgetScopeKind.AGENT, account_id="wrong-level"),
    ):
        with pytest.raises(BudgetConflictError):
            store.create_account(TENANT, invalid, operation_id="invalid")
    with store._connection(write=True) as db:
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        for sql in (
            "UPDATE budget_accounts SET subject_id = 'new' WHERE account_id = 't'",
            "UPDATE budget_accounts SET reserved_cost_units = 1.1 WHERE account_id = 't'",
            "UPDATE budget_accounts SET reserved_cost_units = -1 WHERE account_id = 't'",
            "DELETE FROM budget_events",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)
    first, = store.list_events(TENANT, limit=1)
    second, = store.list_events(TENANT, after_sequence=first.sequence, limit=1)
    assert second.sequence > first.sequence + 1  # other tenant's event is not returned
    assert store.list_events(TENANT, after_sequence=second.sequence) == ()
    assert [event.event_id for event in store.list_events(OTHER)] == ["other-opening"]


def test_pending_reservations_and_settlements_are_scoped_and_paged(tmp_path):
    store = SQLiteBudgetStore(tmp_path / "budget.sqlite")
    store.create_account(TENANT, account(), operation_id="opening")
    store.create_account(
        OTHER, replace(account("other", scope=OTHER), subject_id="other"),
        operation_id="other-opening",
    )
    request = {
        "tenant_account_id": "t", "account_ids": ("t",),
        "amounts": BudgetAmounts(1, 2, 3, 100),
    }
    fingerprint = BudgetReservation.request_fingerprint(**request)
    evidence = {
        "tenant_account_id": "t", "reservation_id": "r2",
        "actual": BudgetUsage(model_requests=1),
        "status": SettlementStatus.PARTIAL, "source": SettlementSource.PROVIDER,
    }
    settlement_hash = BudgetSettlement.settlement_fingerprint(**evidence)
    # Populate future-write records as database fixtures, without an admission API.
    with store._connection(write=True) as db:
        for key, state in (("r2", "outcome_unknown"), ("r1", "reserved"), ("r3", "released")):
            db.execute(
                """INSERT INTO budget_reservations
                   (reservation_id, tenant_account_id, fingerprint, state, amount_model_requests,
                    amount_input_tokens, amount_output_tokens, amount_cost_units, version,
                    created_at, updated_at) VALUES (?, 't', ?, ?, 1, 2, 3, 100, 1, ?, ?)""",
                (key, fingerprint, state, NOW, NOW),
            )
            db.execute(
                """INSERT INTO budget_reservation_accounts
                   (tenant_account_id, reservation_id, position, account_id)
                   VALUES ('t', ?, 0, 't')""",
                (key,),
            )
        db.execute(
            """INSERT INTO budget_settlements
               (settlement_id, tenant_account_id, reservation_id, fingerprint,
                status, source, actual_model_requests, recorded_at)
               VALUES ('s', 't', 'r2', ?, 'partial', 'provider', 1, ?)""",
            (settlement_hash, NOW),
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE budget_settlements SET actual_cost_units = 0")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                """INSERT INTO budget_reservation_accounts
                   (tenant_account_id, reservation_id, position, account_id)
                   VALUES ('other', 'r2', 0, 'other')"""
            )
        columns = {
            row[1] for table in ("budget_reservations", "budget_settlements", "budget_events")
            for row in db.execute(f"PRAGMA table_info({table})")
        }
        assert columns.isdisjoint({"prompt", "api_key", "response", "payload", "metadata"})
    first, = store.list_pending(TENANT, limit=1)
    second, = store.list_pending(TENANT, after_id=first.reservation_id)
    assert (first.reservation_id, second.reservation_id) == ("r1", "r2")
    assert second.state is ReservationState.OUTCOME_UNKNOWN
    assert store.get_reservation(TENANT, "r2") == second
    assert store.get_reservation(OTHER, "r2") is None
    assert store.get_settlement(OTHER, "s") is None
    assert store.get_settlement(TENANT, "s").actual.cost_units is None
    assert store.list_pending(OTHER) == ()
    for method, args in (
        (store.get_account, ("t",)), (store.get_snapshot, ("t",)),
        (store.get_reservation, ("r1",)), (store.get_settlement, ("s",)),
        (store.list_pending, ()), (store.list_events, ()),
    ):
        with pytest.raises(ValueError, match="authorized"):
            method(None, *args)
    for invalid in (0, True, 201):
        with pytest.raises(ValueError):
            store.list_events(TENANT, limit=invalid)
    with pytest.raises(ValueError):
        store.list_events(TENANT, after_sequence=-1)


def test_schema_version_namespace_and_rejected_migrations(tmp_path):
    path = tmp_path / "shared.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 8")
        db.execute("CREATE TABLE other_module (id INTEGER)")
    assert SQLiteBudgetStore(path).initialize() == SCHEMA_VERSION
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 8
        db.execute("UPDATE budget_schema SET version = 99")
    with pytest.raises(BudgetSchemaError, match="version"):
        SQLiteBudgetStore(path)
    unversioned = tmp_path / "unversioned.sqlite"
    with closing(sqlite3.connect(unversioned)) as db:
        db.execute("CREATE TABLE budget_accounts (unrecognized TEXT)")
    with pytest.raises(BudgetSchemaError, match="unversioned"):
        SQLiteBudgetStore(unversioned)
    with closing(sqlite3.connect(unversioned)) as db:
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [("budget_accounts",)]


def test_account_survives_independent_process_restart(tmp_path):
    path = tmp_path / "budget.sqlite"
    store = SQLiteBudgetStore(path)
    store.create_account(TENANT, account(), operation_id="opening")
    result = subprocess.run(
        [sys.executable, "-c", """
import sys
from agent_engineering.budget_models import BudgetReadScope
from agent_engineering.budget_store import SQLiteBudgetStore
store = SQLiteBudgetStore(sys.argv[1])
print(store.get_account(BudgetReadScope("t"), "t").limits.cost_units)
""", str(path)],
        capture_output=True, text=True, check=True, timeout=15,
    )
    assert result.stdout.strip() == "123"



def test_failed_initial_migration_rolls_back_and_can_be_retried(tmp_path, monkeypatch):
    from agent_engineering import budget_store

    path = tmp_path / "budget.sqlite"
    with monkeypatch.context() as patch:
        patch.setattr(budget_store, "_SCHEMA", (*budget_store._SCHEMA, "INVALID MIGRATION"))
        with pytest.raises(sqlite3.OperationalError):
            SQLiteBudgetStore(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == []
    assert SQLiteBudgetStore(path).initialize() == SCHEMA_VERSION


@pytest.mark.parametrize(("object_name", "fragment", "replacement"), [
    ("budget_events_no_update", None, "DROP TRIGGER budget_events_no_update"),
    ("budget_events_cursor", None, "DROP INDEX budget_events_cursor"),
    ("budget_accounts", "updated_at TEXT NOT NULL", "changed_at TEXT NOT NULL"),
    ("budget_accounts", "updated_at TEXT NOT NULL", "updated_at INTEGER NOT NULL"),
    ("budget_settlements", """,
        FOREIGN KEY (tenant_account_id, reservation_id)
            REFERENCES budget_reservations (tenant_account_id, reservation_id)""", ""),
    ("budget_events", "event_id TEXT NOT NULL UNIQUE", "event_id TEXT COLLATE NOCASE UNIQUE"),
    ("budget_settlements", "TEXT PRIMARY KEY", "TEXT NOT NULL UNIQUE"),
    ("budget_accounts", "CHECK (scale = 1000000)", ""),
])
def test_reopen_rejects_schema_drift_without_repair(tmp_path, object_name, fragment, replacement):
    path = tmp_path / "budget.sqlite"
    store = SQLiteBudgetStore(path)
    store.create_account(TENANT, account(), operation_id="opening")
    with closing(sqlite3.connect(path)) as db, db:
        if fragment is None:
            db.execute(replacement)
        else:
            original, = db.execute(
                "SELECT sql FROM sqlite_schema WHERE name = ?", (object_name,),
            ).fetchone()
            assert fragment in original
            db.execute("PRAGMA writable_schema = ON")
            db.execute(
                "UPDATE sqlite_schema SET sql = ? WHERE name = ?",
                (original.replace(fragment, replacement), object_name),
            )
            db.execute("PRAGMA writable_schema = OFF")
    with pytest.raises(BudgetSchemaError, match=object_name):
        SQLiteBudgetStore(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT event_id FROM budget_events").fetchone() == ("opening",)


def _seed_settlement_reservation(db):
    db.execute(
        """INSERT INTO budget_reservations
           (reservation_id, tenant_account_id, fingerprint, state, amount_model_requests,
            amount_input_tokens, amount_output_tokens, amount_cost_units, version,
            created_at, updated_at)
           VALUES ('r', 't', ?, 'reserved', 1, 1, 1, 1, 1, ?, ?)""",
        ("a" * 64, NOW, NOW),
    )


def _insert_settlement(db, status, amounts):
    db.execute(
        """INSERT INTO budget_settlements
           (settlement_id, tenant_account_id, reservation_id, fingerprint, status, source,
            actual_model_requests, actual_input_tokens, actual_output_tokens, actual_cost_units,
            recorded_at) VALUES ('s', 't', 'r', ?, ?, 'provider', ?, ?, ?, ?, ?)""",
        ("a" * 64, status, *amounts, NOW),
    )


@pytest.mark.parametrize("status", ["unknown", "partial", "complete", "overrun"])
@pytest.mark.parametrize("amounts,allowed", [
    ((None, None, None, None), {"unknown"}),
    ((None, None, None, 0), {"partial"}),
    ((1, 0, 0, None), {"partial"}),
    ((1, 0, 0, 0), {"complete", "overrun"}),
])
def test_settlement_sql_status_matches_nullable_usage(tmp_path, status, amounts, allowed):
    store = SQLiteBudgetStore(tmp_path / "budget.sqlite")
    store.create_account(TENANT, account(), operation_id="opening")
    with store._connection(write=True) as db:
        _seed_settlement_reservation(db)
        if status not in allowed:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                _insert_settlement(db, status, amounts)
        else:
            _insert_settlement(db, status, amounts)
            row = db.execute(
                "SELECT actual_model_requests, actual_input_tokens, actual_output_tokens,"
                " actual_cost_units FROM budget_settlements",
            ).fetchone()
            assert tuple(row) == amounts


@pytest.mark.parametrize("valid", [True, False])
def test_v1_migration_preserves_evidence_or_rolls_back(tmp_path, valid):
    from agent_engineering import budget_store

    path = tmp_path / "budget.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        for statement in budget_store._SCHEMA:
            db.execute(statement)
        db.execute("INSERT INTO budget_schema VALUES (1, 1)")
        db.execute(
            """INSERT INTO budget_accounts (
                   account_id, tenant_account_id, kind, subject_id, currency, scale,
                   committed_model_requests, committed_input_tokens, committed_output_tokens,
                   committed_cost_units, reserved_model_requests, reserved_input_tokens,
                   reserved_output_tokens, reserved_cost_units, version, created_at, updated_at
               ) VALUES ('t','t','tenant','subject','USD',1000000,0,0,0,0,0,0,0,0,1,?,?)""",
            (NOW, NOW),
        )
        _seed_settlement_reservation(db)
        _insert_settlement(db, "partial" if valid else "unknown", (None, None, None, 0))
        old_schema, = db.execute(
            "SELECT sql FROM sqlite_schema WHERE name = 'budget_settlements'",
        ).fetchone()
    if valid:
        assert SQLiteBudgetStore(path).initialize() == SCHEMA_VERSION
        assert SQLiteBudgetStore(path).get_account(TENANT, "t") is not None
    else:
        with pytest.raises(BudgetSchemaError, match="invalid settlement evidence"):
            SQLiteBudgetStore(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT version FROM budget_schema").fetchone() == (
            SCHEMA_VERSION if valid else 1,
        )
        assert db.execute("SELECT actual_cost_units FROM budget_settlements").fetchone() == (0,)
        new_schema, = db.execute(
            "SELECT sql FROM sqlite_schema WHERE name = 'budget_settlements'",
        ).fetchone()
        if valid:
            assert "actual_known_dimensions" in new_schema
        else:
            assert new_schema == old_schema
