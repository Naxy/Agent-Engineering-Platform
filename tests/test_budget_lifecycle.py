import multiprocessing
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

import pytest
from test_budget_reservation import PATH, build_store
from test_budget_store import OTHER, TENANT

from agent_engineering.budget_models import (
    MAX_BUDGET_INTEGER,
    BudgetAmounts,
    BudgetEventType,
    BudgetUsage,
    ReservationState,
    SettlementSource,
    SettlementStatus,
)
from agent_engineering.budget_store import SCHEMA_VERSION, BudgetConflictError, SQLiteBudgetStore
from agent_engineering.checkpoint import CheckpointLeaseRejected
from agent_engineering.execution import tool_ledger_worker_lease
from agent_engineering.worker import SQLiteWorkerLeaseStore


def prepare(path):
    store = build_store(path)
    store.reserve(TENANT, "attempt", "r", BudgetAmounts(1, 4, 6, 10))
    return store


def test_release_only_before_dispatch_and_replays(tmp_path):
    store = prepare(tmp_path / "budget.sqlite")
    released = store.release(TENANT, "attempt", operation_id="release")
    assert released.state is ReservationState.RELEASED
    assert store.release(TENANT, "attempt", operation_id="release") == released
    with pytest.raises(BudgetConflictError):
        store.begin_dispatch(TENANT, "attempt", operation_id="release")
    with pytest.raises(BudgetConflictError):
        store.begin_dispatch(TENANT, "attempt", operation_id="dispatch")
    assert all(store.get_account(TENANT, key).reserved == BudgetAmounts() for key in PATH)
    event_types = [item.event_type for item in store.list_events(TENANT)]
    assert event_types.count(BudgetEventType.RELEASE) == 4


def test_unknown_partial_zero_overrun_and_final_projection(tmp_path):
    store = prepare(tmp_path / "budget.sqlite")
    assert store.begin_dispatch(TENANT, "attempt", operation_id="dispatch")
    assert not store.begin_dispatch(TENANT, "attempt", operation_id="dispatch")
    with pytest.raises(BudgetConflictError):
        store.release(TENANT, "attempt", operation_id="release")
    unknown = store.settle(TENANT, "attempt", BudgetUsage(), operation_id="unknown")
    assert unknown.status is SettlementStatus.UNKNOWN
    partial = store.settle(
        TENANT, "attempt", BudgetUsage(cost_units=12, input_tokens=0), operation_id="partial",
    )
    assert partial.status is SettlementStatus.PARTIAL
    assert partial.actual.input_tokens == 0
    assert partial.actual.output_tokens is None
    for key in PATH:
        assert store.get_account(TENANT, key).reserved.cost_units == 12
    with pytest.raises(BudgetConflictError, match="contradicts"):
        store.settle(TENANT, "attempt", BudgetUsage(1, 0, 0, 11), operation_id="low")
    usage = BudgetUsage(1, 0, 0, 12)
    final = store.settle(
        TENANT, "attempt", usage, operation_id="resolved", source=SettlementSource.RECONCILIATION,
    )
    assert final.status is SettlementStatus.OVERRUN
    assert store.settle(
        TENANT, "attempt", usage, operation_id="resolved", source=SettlementSource.RECONCILIATION,
    ) == final
    assert store.settle(TENANT, "attempt", BudgetUsage(), operation_id="unknown") == unknown
    assert store.get_settlement(OTHER, "resolved") is None
    assert store.list_settlements(OTHER, "attempt") == ()
    first, = store.list_settlements(TENANT, "attempt", limit=1)
    assert first == partial
    remaining = store.list_settlements(TENANT, "attempt", after_id=first.settlement_id)
    assert remaining == (final, unknown)
    with pytest.raises(BudgetConflictError, match="conflicts"):
        store.settle(TENANT, "attempt", BudgetUsage(0, 0, 0, 0), operation_id="resolved")
    with pytest.raises(BudgetConflictError):
        store.settle(TENANT, "attempt", usage, operation_id="second")
    assert store.list_pending(TENANT) == ()
    for key in PATH:
        account = store.get_account(TENANT, key)
        assert account.reserved == BudgetAmounts()
        assert account.committed == BudgetAmounts(1, 0, 0, 12)
    with store._connection(write=True) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE budget_reservations SET state = 'released'")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM budget_lifecycle_operations")


def test_overflow_rolls_back_prior_ancestor_changes(tmp_path):
    store = prepare(tmp_path / "budget.sqlite")
    store.begin_dispatch(TENANT, "attempt", operation_id="dispatch")
    with store._connection(write=True) as db:
        db.execute(
            "UPDATE budget_accounts SET committed_cost_units = ? WHERE account_id = 'r'",
            (MAX_BUDGET_INTEGER - 10,),
        )
    before = store.list_events(TENANT)
    with pytest.raises(ValueError, match="SQLite integer"):
        store.settle(TENANT, "attempt", BudgetUsage(1, 0, 0, 11), operation_id="overflow")
    assert store.get_settlement(TENANT, "overflow") is None
    assert store.list_events(TENANT) == before
    assert all(store.get_account(TENANT, key).reserved.cost_units == 10 for key in PATH)


def test_worker_takeover_fences_all_lifecycle_mutations(tmp_path):
    path = tmp_path / "budget.sqlite"
    store = build_store(path)
    leases = SQLiteWorkerLeaseStore(path)
    store.reserve(TENANT, "attempt", "r", BudgetAmounts(1), run_id="subject")
    with pytest.raises(CheckpointLeaseRejected):
        store.begin_dispatch(TENANT, "attempt", operation_id="dispatch")
    now = time.time()
    old = leases.acquire("subject", "old", 5, now=now - 30)
    with tool_ledger_worker_lease(str(path), old), pytest.raises(CheckpointLeaseRejected):
        store.release(TENANT, "attempt", operation_id="release")
    new = leases.acquire("subject", "new", 30, now=now)
    with tool_ledger_worker_lease(str(path), new):
        assert store.begin_dispatch(TENANT, "attempt", operation_id="dispatch")
    with tool_ledger_worker_lease(str(path), old), pytest.raises(CheckpointLeaseRejected):
        store.settle(TENANT, "attempt", BudgetUsage(1, 0, 0, 0), operation_id="late")
    with pytest.raises(CheckpointLeaseRejected):
        store.settle(
            TENANT, "attempt", BudgetUsage(1, 0, 0, 0), operation_id="manual",
            source=SettlementSource.RECONCILIATION,
        )
    with tool_ledger_worker_lease(str(path), new):
        assert store.settle(
            TENANT, "attempt", BudgetUsage(1, 0, 0, 0), operation_id="complete",
        ).status is SettlementStatus.COMPLETE


def _race_lifecycle(path, gate, results, action, worker):
    store = SQLiteBudgetStore(path)
    if not gate.wait(15):
        raise TimeoutError("lifecycle race did not start")
    if action == "dispatch":
        results.put(store.begin_dispatch(TENANT, "attempt", operation_id="dispatch"))
    else:
        try:
            store.settle(TENANT, "attempt", BudgetUsage(1, 0, 0, 0), operation_id=worker)
        except BudgetConflictError:
            results.put(False)
        else:
            results.put(True)


@pytest.mark.parametrize("action", ["dispatch", "settle"])
def test_processes_cannot_both_dispatch_or_settle(tmp_path, action):
    path = tmp_path / "budget.sqlite"
    store = prepare(path)
    ctx = multiprocessing.get_context("spawn")
    gate, results = ctx.Event(), ctx.Queue()
    if action == "settle":
        store.begin_dispatch(TENANT, "attempt", operation_id="dispatch")
    children = [
        ctx.Process(target=_race_lifecycle, args=(path, gate, results, action, f"w{n}"))
        for n in range(2)
    ]
    try:
        for child in children:
            child.start()
        gate.set()
        assert sorted(results.get(timeout=15) for _ in children) == [False, True]
        for child in children:
            child.join(10)
            assert child.exitcode == 0
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
                child.join(5)
        results.close()
    state = ReservationState.SETTLED if action == "settle" else ReservationState.OUTCOME_UNKNOWN
    assert store.get_reservation(TENANT, "attempt").state is state
    if action == "settle":
        assert len(store.list_settlements(TENANT, "attempt")) == 1
        assert all(store.get_account(TENANT, key).committed == BudgetAmounts(1) for key in PATH)


@pytest.mark.parametrize("boundary", ["before", "during", "after"])
def test_settlement_process_exit_recovery(tmp_path, boundary):
    path = tmp_path / "budget.sqlite"
    store = prepare(path)
    store.begin_dispatch(TENANT, "attempt", operation_id="dispatch")
    finished = subprocess.run(
        [sys.executable, "-c", """
import os
import sys
from contextlib import contextmanager
from agent_engineering.budget_models import BudgetReadScope, BudgetUsage
from agent_engineering.budget_store import SQLiteBudgetStore

path, boundary = sys.argv[1:]

class CrashStore(SQLiteBudgetStore):
    armed = False

    @contextmanager
    def _connection(self, **kwargs):
        with super()._connection(**kwargs) as connection:
            if self.armed and boundary == "during":
                def crash(sql):
                    if "INSERT INTO budget_events" in sql:
                        os._exit(73)
                connection.set_trace_callback(crash)
            yield connection

store = CrashStore(path)
store.armed = True
if boundary == "before":
    os._exit(73)
store.settle(BudgetReadScope("t"), "attempt", BudgetUsage(1, 0, 0, 0), operation_id="actual")
if boundary == "after":
    os._exit(73)
""", str(path), boundary], capture_output=True, text=True, timeout=15,
    )
    assert finished.returncode == 73, finished.stderr
    assert (store.get_settlement(TENANT, "actual") is not None) is (boundary == "after")
    assert store.settle(
        TENANT, "attempt", BudgetUsage(1, 0, 0, 0), operation_id="actual",
    ).status is SettlementStatus.COMPLETE
    for key in PATH:
        assert store.get_account(TENANT, key).committed == BudgetAmounts(1)
        assert store.get_account(TENANT, key).reserved == BudgetAmounts()


def test_v3_legacy_reservation_never_acquires_unused_release_permission(tmp_path, monkeypatch):
    from agent_engineering import budget_store

    path = tmp_path / "budget.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        for sql in (*budget_store._SCHEMA, *budget_store._MIGRATIONS[1],
                    *budget_store._MIGRATIONS[2]):
            db.execute(sql)
        db.execute("INSERT INTO budget_schema VALUES (1, 3)")
        db.execute(
            """INSERT INTO budget_accounts (
                   account_id, tenant_account_id, kind, subject_id, currency, scale,
                   committed_model_requests, committed_input_tokens, committed_output_tokens,
                   committed_cost_units, reserved_model_requests, reserved_input_tokens,
                   reserved_output_tokens, reserved_cost_units, version, created_at, updated_at
               ) VALUES ('t','t','tenant','subject','USD',1000000,0,0,0,0,1,0,0,0,1,?,?)""",
            ("2026-12-06T00:00:00+00:00",) * 2,
        )
        from agent_engineering.budget_models import BudgetReservation

        fingerprint = BudgetReservation.request_fingerprint(
            tenant_account_id="t", account_ids=("t",), amounts=BudgetAmounts(1),
        )
        db.execute(
            """INSERT INTO budget_reservations (
                   reservation_id, tenant_account_id, fingerprint, state, amount_model_requests,
                   amount_input_tokens, amount_output_tokens, amount_cost_units, version,
                   created_at, updated_at
               ) VALUES ('legacy','t',?,'reserved',1,0,0,0,1,?,?)""",
            (fingerprint, "2026-12-06T00:00:00+00:00", "2026-12-06T00:00:00+00:00"),
        )
        db.execute(
            """INSERT INTO budget_reservation_accounts
               (tenant_account_id,reservation_id,position,account_id)
               VALUES ('t','legacy',0,'t')""",
        )
    with monkeypatch.context() as patch:
        patch.setitem(budget_store._MIGRATIONS, 3, (*budget_store._MIGRATIONS[3], "INVALID"))
        with pytest.raises(sqlite3.OperationalError):
            SQLiteBudgetStore(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT version FROM budget_schema").fetchone() == (3,)
        saved = db.execute("SELECT reservation_id FROM budget_reservations").fetchone()
        assert saved == ("legacy",)
        assert "dispatch_tracked" not in {
            row[1] for row in db.execute("PRAGMA table_info(budget_reservations)")
        }
    store = SQLiteBudgetStore(path)
    assert store.initialize() == SCHEMA_VERSION
    with pytest.raises(BudgetConflictError):
        store.release(TENANT, "legacy", operation_id="unsafe")
    assert store.settle(
        TENANT, "legacy", BudgetUsage(0, 0, 0, 0), operation_id="reconcile",
        source=SettlementSource.RECONCILIATION,
    ).status is SettlementStatus.COMPLETE
