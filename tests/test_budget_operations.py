import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from test_budget_reservation import PATH, build_store
from test_budget_store import OTHER, TENANT

from agent_engineering.budget_models import BudgetAmounts, BudgetEventType, BudgetUsage
from agent_engineering.budget_operations import BudgetOperations, reconcile, recover_unused
from agent_engineering.budget_store import (
    BudgetConflictError,
    BudgetSchemaError,
    SQLiteBudgetStore,
    _LifecycleRequest,
)
from agent_engineering.checkpoint import CheckpointLeaseRejected
from agent_engineering.execution import tool_ledger_worker_lease
from agent_engineering.worker import SQLiteWorkerLeaseStore


@pytest.fixture
def ledger(tmp_path):
    path = tmp_path / "budget.sqlite"
    return path, build_store(path), BudgetOperations(path, TENANT)


def test_lifecycle_account_projections_and_redacted_inspection(ledger):
    path, store, ops = ledger
    store.reserve(TENANT, "pending", "r", BudgetAmounts(1, 1, 2, 3))
    store.reserve(
        TENANT,
        "used",
        "r",
        BudgetAmounts(1, 2, 3, 4),
        provider_attempt_id="secret-provider-correlation",
    )
    store.begin_dispatch(TENANT, "used", operation_id="secret-dispatch")
    store.settle(TENANT, "used", BudgetUsage(1, 3), operation_id="partial")
    before = path.read_bytes()
    reservation = ops.reservation("used")
    assert reservation["dispatch_operations"] == 1
    assert reservation["held"]["input_tokens"] == 3
    assert "secret-" not in str(reservation)
    assert "fingerprint" not in str(ops.settlements("used"))
    assert "secret-" not in str(ops.events())
    hierarchy = ops.account("r")
    assert [r["account_id"] for r in hierarchy] == list(PATH)
    assert all(r["concurrent_occupied"] == 2 for r in hierarchy)
    assert all("subject_id" not in r for r in hierarchy)
    assert not ops.verify(subject="reservation")["findings"]
    assert {r["status"] for r in ops.verify(subject="account")["findings"]} == {"indeterminate"}
    assert before == path.read_bytes()
    settlement = reconcile(
        store, TENANT, "used", operation_id="final", actual=BudgetUsage(1, 3, 2, 7)
    )
    assert settlement == reconcile(
        store, TENANT, "used", operation_id="final", actual=BudgetUsage(1, 3, 2, 7)
    )
    with pytest.raises(BudgetConflictError):
        reconcile(store, TENANT, "used", operation_id="final", actual=BudgetUsage(1, 3, 2, 8))
    store.release(TENANT, "pending", operation_id="release")
    assert not ops.verify(subject="account")["findings"]
    assert not ops.verify(subject="reservation")["findings"]


def test_tenant_isolation_filters_and_page_limits(ledger):
    path, store, ops = ledger
    foreign = BudgetOperations(path, OTHER)
    for i in range(205):
        store.reserve(TENANT, f"item-{i:03}", "r", BudgetAmounts(1))
    first = ops.pending(limit=200)
    rest = ops.pending(after_id=first[-1]["reservation_id"], limit=200)
    assert len(first) == 200 and len(rest) == 5
    assert [item["reservation_id"] for item in first + rest] == [f"item-{i:03}" for i in range(205)]
    with pytest.raises(BudgetSchemaError):
        ops.pending(limit=201)
    for method, args in (
        (foreign.account, ("r",)),
        (foreign.reservation, ("item-000",)),
    ):
        assert method(*args) is None
    assert not foreign.pending()
    assert not foreign.settlements("item-000")
    assert not foreign.events(account_id="r", reservation_id="item-000")
    assert foreign.verify(subject="reservation")["checked"] == 0
    (event,) = ops.events(account_id="a", event_type=BudgetEventType.RESERVE, limit=1)
    (last,) = ops.events(
        account_id="a",
        event_type=BudgetEventType.RESERVE,
        after_sequence=event["sequence"],
        limit=1,
    )
    assert event["reservation_id"] == "item-000"
    assert last["reservation_id"] == "item-001"
    page = ops.verify(subject="reservation", limit=200)
    assert page["checked"] == 200
    assert ops.verify(subject="reservation", after_id=page["next_after_id"])["checked"] == 5


def test_detects_path_drift_and_missing_events_without_repairs(ledger):
    path, store, ops = ledger
    store.reserve(TENANT, "lost-path", "r", BudgetAmounts(1, 2, 3, 4))
    store.reserve(TENANT, "lost-event", "r", BudgetAmounts(1, 2, 3, 4))
    store.begin_dispatch(TENANT, "lost-event", operation_id="dispatch")
    with closing(sqlite3.connect(path)) as db, db:
        (definition,) = db.execute(
            "SELECT sql FROM sqlite_schema WHERE name = 'budget_events_no_delete'",
        ).fetchone()
        db.execute("DROP TRIGGER budget_events_no_delete")
        db.execute("DELETE FROM budget_events WHERE event_type = 'mark_unknown'")
        db.execute(definition)
        db.execute(
            "DELETE FROM budget_reservation_accounts WHERE reservation_id = 'lost-path' "
            "AND position = 3"
        )
        db.execute("UPDATE budget_accounts SET committed_cost_units = 100 WHERE account_id = 'u'")
        db.execute("UPDATE budget_accounts SET version = 99 WHERE account_id = 'r'")
    before = path.read_bytes()
    codes = {r["code"] for r in ops.verify(subject="reservation")["findings"]}
    assert {"invalid_reservation_path_or_record", "missing_or_invalid_lifecycle_event"} <= codes
    codes = {r["code"] for r in ops.verify(subject="account")["findings"]}
    assert {"reserved_projection_drift", "account_event_version_or_timestamp_mismatch"} <= codes
    assert before == path.read_bytes()


def test_wrong_schema_and_missing_db_are_never_initialized(tmp_path, ledger):
    path, _, ops = ledger
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE budget_schema SET version = 3")
    before = path.read_bytes()
    with pytest.raises(BudgetSchemaError, match="v4 schema"):
        ops.verify(subject="account")
    assert path.read_bytes() == before
    missing = tmp_path / "missing.sqlite"
    with pytest.raises(BudgetSchemaError):
        BudgetOperations(missing, TENANT).pending()
    assert not missing.exists()
    with pytest.raises(BudgetSchemaError, match="read-only"):
        SQLiteBudgetStore(path, read_only=True).initialize()


def test_cross_tenant_path_reference_never_printed(ledger):
    path, store, ops = ledger
    store.reserve(TENANT, "broken", "r", BudgetAmounts(1))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            """UPDATE budget_reservation_accounts SET account_id = 'foreign-sensitive'
               WHERE reservation_id = 'broken' AND position = 3""",
        )
    with pytest.raises(BudgetSchemaError) as failure:
        ops.reservation("broken")
    assert "foreign-sensitive" not in str(failure.value)
    report = ops.verify(subject="reservation")
    assert "foreign-sensitive" not in str(report)
    assert "budget_reservation_accounts_invalid_account_reference" in str(report)


def test_read_snapshot_excludes_uncommitted_writer_in_wal(ledger):
    path, store, ops = ledger
    store.reserve(TENANT, "one", "t", BudgetAmounts(1, 0, 0, 1))
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE budget_accounts SET reserved_cost_units = 2 WHERE account_id = 't'")
        assert not ops.verify(subject="account")["findings"]
        db.rollback()
    assert not ops.verify(subject="account")["findings"]


def test_explicit_recovery_rechecks_worker_after_discovery(ledger):
    path, store, ops = ledger
    leases = SQLiteWorkerLeaseStore(path)
    cutoff = datetime.now(UTC) - timedelta(minutes=1)
    old = (cutoff - timedelta(seconds=1)).isoformat()
    store.reserve(TENANT, "unused", "r", BudgetAmounts(1), run_id="subject")
    with store._connection(write=True) as db:
        db.execute("UPDATE budget_reservations SET created_at = ?, updated_at = ?", (old, old))
    assert ops.recovery(older_than=cutoff)[0]["can_release_unused"]
    stale = leases.acquire("subject", "stale", 5, now=time.time() - 30)
    owner = leases.acquire("subject", "current", 30)
    assert not ops.recovery(older_than=cutoff)
    with tool_ledger_worker_lease(str(path), stale), pytest.raises(CheckpointLeaseRejected):
        recover_unused(store, TENANT, "unused", operation_id="recover", older_than=cutoff)
    leases.release(owner)
    with pytest.raises(BudgetConflictError):
        recover_unused(store, OTHER, "unused", operation_id="recover", older_than=cutoff)
    released = recover_unused(store, TENANT, "unused", operation_id="recover", older_than=cutoff)
    assert released == recover_unused(
        store,
        TENANT,
        "unused",
        operation_id="recover",
        older_than=cutoff,
    )
    with pytest.raises(BudgetConflictError):
        recover_unused(
            store,
            TENANT,
            "unused",
            operation_id="recover",
            older_than=cutoff - timedelta(seconds=1),
        )


def test_cli_rejects_mutation_commands_and_reports_corruption(ledger):
    path, store, _ = ledger
    store.reserve(TENANT, "one", "t", BudgetAmounts(1))
    with store._connection(write=True) as db:
        db.execute("UPDATE budget_accounts SET reserved_model_requests = 8 WHERE account_id = 't'")
    args = [
        sys.executable,
        "-m",
        "agent_engineering.budget_operations",
        "--database",
        str(path),
        "--tenant",
        "t",
    ]
    before = path.read_bytes()
    result = subprocess.run([*args, "verify", "account"], capture_output=True, timeout=20)
    assert result.returncode == 1, result.stderr
    assert b"reserved_projection_drift" in result.stdout
    mutation = subprocess.run([*args, "recover-unused"], capture_output=True, timeout=20)
    assert mutation.returncode == 2
    assert before == path.read_bytes()


def test_complete_evidence_detects_committed_drift(ledger):
    _, store, ops = ledger
    store.reserve(TENANT, "settled", "t", BudgetAmounts(1, 0, 0, 4))
    store.begin_dispatch(TENANT, "settled", operation_id="dispatch")
    reconcile(store, TENANT, "settled", operation_id="receipt", actual=BudgetUsage(1, 0, 0, 5))
    with store._connection(write=True) as db:
        db.execute("UPDATE budget_accounts SET committed_cost_units = 4 WHERE account_id = 't'")
    assert {
        "id": "t",
        "code": "committed_projection_drift",
        "dimension": "cost_units",
        "status": "inconsistent",
    } in ops.verify(subject="account")["findings"]


def test_crash_after_dispatch_remains_visible_to_operations(ledger):
    path, _, ops = ledger
    script = """
import os
import sys
from agent_engineering.budget_models import BudgetAmounts, BudgetReadScope
from agent_engineering.budget_store import SQLiteBudgetStore
store = SQLiteBudgetStore(sys.argv[1])
scope = BudgetReadScope("t")
store.reserve(scope, "lost", "t", BudgetAmounts(1, 0, 0, 4))
store.begin_dispatch(scope, "lost", operation_id="dispatch")
os._exit(73)
"""
    result = subprocess.run([sys.executable, "-c", script, str(path)], timeout=20)
    assert result.returncode == 73
    reservation = ops.reservation("lost")
    assert reservation["dispatch_operations"] == 1
    assert reservation["state"] == "outcome_unknown"
    assert reservation["held"]["cost_units"] == 4
    assert not ops.verify(subject="reservation")["findings"]
    assert {r["status"] for r in ops.verify(subject="account")["findings"]} == {"indeterminate"}


@pytest.mark.parametrize("recovery", [False, True])
def test_release_fingerprint_can_be_verified_and_detects_altered_evidence(ledger, recovery):
    path, store, ops = ledger
    store.reserve(TENANT, "unused", "r", BudgetAmounts(1))
    if recovery:
        cutoff = datetime.now(UTC) - timedelta(minutes=1)
        old = (cutoff - timedelta(seconds=1)).isoformat()
        with store._connection(write=True) as db:
            db.execute("UPDATE budget_reservations SET created_at = ?, updated_at = ?", (old, old))
        recover_unused(store, TENANT, "unused", operation_id="release", older_than=cutoff)
    else:
        store.release(TENANT, "unused", operation_id="release")
    assert not ops.verify(subject="reservation")["findings"]
    assert not ops.verify(subject="account")["findings"]
    assert all("before:" not in str(event) for event in ops.events())
    with closing(sqlite3.connect(path)) as db, db:
        name = "budget_lifecycle_operations_no_update"
        (definition,) = db.execute(
            "SELECT sql FROM sqlite_schema WHERE name = ?", (name,)
        ).fetchone()
        db.execute("DROP TRIGGER budget_lifecycle_operations_no_update")
        db.execute("UPDATE budget_lifecycle_operations SET fingerprint = ?", ("0" * 64,))
        db.execute(definition)
    assert ops.verify(subject="reservation")["findings"] == [
        {"id": "unused", "code": "lifecycle_fingerprint_mismatch", "status": "inconsistent"},
    ]


def test_historical_recovery_without_cutoff_is_indeterminate(ledger, monkeypatch):
    _, store, ops = ledger
    monkeypatch.setattr(_LifecycleRequest, "release_evidence", "")
    cutoff = datetime.now(UTC) - timedelta(minutes=1)
    old = (cutoff - timedelta(seconds=1)).isoformat()
    for key in ("direct", "recovered"):
        store.reserve(TENANT, key, "r", BudgetAmounts(1))
    with store._connection(write=True) as db:
        db.execute(
            "UPDATE budget_reservations SET created_at = ?, updated_at = ?"
            " WHERE reservation_id = ?",
            (old, old, "recovered"),
        )
    store.release(TENANT, "direct", operation_id="release")
    recover_unused(store, TENANT, "recovered", operation_id="recover", older_than=cutoff)
    assert ops.verify(subject="reservation")["findings"] == [
        {
            "id": "recovered",
            "code": "historical_release_fingerprint_indeterminate",
            "status": "indeterminate",
        },
    ]


def test_live_scan_cursor_does_not_capture_earlier_inserts(ledger):
    _, store, ops = ledger
    store.reserve(TENANT, "mid", "r", BudgetAmounts(1))
    page = ops.verify(subject="reservation", limit=1)
    assert page["next_after_id"] == "mid"
    store.reserve(TENANT, "early", "r", BudgetAmounts(1))
    store.reserve(TENANT, "next", "r", BudgetAmounts(1))
    assert ops.verify(subject="reservation", after_id="mid")["checked"] == 1
    assert ops.verify(subject="reservation")["checked"] == 3


def test_cli_help_states_full_file_authorization_boundary():
    result = subprocess.run(
        [sys.executable, "-m", "agent_engineering.budget_operations", "--help"],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    help_text = " ".join(result.stdout.split())
    assert "authorized to read the entire SQLite ledger file" in help_text
    assert "does not authenticate" in help_text
    assert "use BudgetOperations behind an authorized trusted host" in help_text
