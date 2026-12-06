import multiprocessing
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace

import pytest
from test_budget_store import OTHER, TENANT, account

from agent_engineering.budget_models import (
    MAX_BUDGET_INTEGER,
    BudgetAmounts,
    BudgetEventType,
    BudgetScopeKind,
    BudgetUsage,
)
from agent_engineering.budget_store import (
    SCHEMA_VERSION,
    BudgetConflictError,
    BudgetReservationRejected,
    SQLiteBudgetStore,
)

PATH = ("t", "u", "a", "r")


def build_store(path, *, constrained=None, limits=None, concurrent_limit=None):
    store = SQLiteBudgetStore(path)
    parent = None
    for key, kind in zip(PATH, BudgetScopeKind, strict=True):
        entry = account(key, kind=kind, parent=parent)
        entry = replace(
            entry, limits=limits if key == constrained and limits is not None else BudgetUsage(),
            concurrent_limit=concurrent_limit if key == constrained else None,
        )
        store.create_account(TENANT, entry, operation_id=f"open-{key}")
        parent = key
    return store


def reserve(store, key="try", cost=4):
    return store.reserve(
        TENANT, key, "r", BudgetAmounts(1, 2, 3, cost), run_id="subject",
    )


@pytest.mark.parametrize("constrained", PATH)
def test_any_level_rejection_preserves_every_projection(tmp_path, constrained):
    store = build_store(
        tmp_path / "budget.sqlite", constrained=constrained, limits=BudgetUsage(cost_units=3),
    )
    for _ in range(2):
        with pytest.raises(BudgetReservationRejected) as denied:
            reserve(store)
        assert (denied.value.account_id, denied.value.dimension) == (constrained, "cost_units")
    assert store.get_reservation(TENANT, "try") is None
    other = replace(account("other", scope=OTHER), subject_id="other")
    store.create_account(OTHER, other, operation_id="other-open")
    with pytest.raises(BudgetConflictError):
        store.reserve(OTHER, "try", "other", BudgetAmounts(1))
    assert [event.event_id for event in store.list_events(OTHER)] == ["other-open"]
    for key in PATH:
        view = store.get_account(TENANT, key)
        assert (view.version, view.reserved) == (1, BudgetAmounts())
    assert [event.event_type for event in store.list_events(TENANT)][4:] == [BudgetEventType.REJECT]
    with pytest.raises(BudgetConflictError):
        reserve(store, cost=3)


def test_exact_limit_and_idempotency_survive_reopen(tmp_path):
    path = tmp_path / "budget.sqlite"
    store = build_store(path, constrained="u", limits=BudgetUsage(cost_units=4))
    first = reserve(store)
    reopened = SQLiteBudgetStore(path)
    assert first.account_ids == PATH
    assert reserve(reopened) == first
    assert reopened.get_reservation(OTHER, first.reservation_id) is None
    with pytest.raises(BudgetConflictError):
        reserve(reopened, cost=3)
    assert [reopened.get_account(TENANT, key).version for key in PATH] == [2] * 4
    assert [reopened.get_account(TENANT, key).reserved for key in PATH] == [first.amounts] * 4
    assert [event.event_type for event in reopened.list_events(TENANT)][4:] == [
        BudgetEventType.RESERVE,
    ] * 4
    original = account("t")
    assert reopened.create_account(
        TENANT, replace(original, limits=BudgetUsage()), operation_id="open-t",
    ).version == 2
    with pytest.raises(BudgetReservationRejected):
        reserve(reopened, key="next")


def test_scope_run_binding_and_integer_ceiling(tmp_path):
    store = build_store(tmp_path / "budget.sqlite")
    with pytest.raises(BudgetConflictError):
        store.reserve(OTHER, "try", "r", BudgetAmounts(1))
    with pytest.raises(BudgetConflictError):
        store.reserve(TENANT, "try", "a", BudgetAmounts(1), run_id="subject")
    with pytest.raises(ValueError):
        store.reserve(TENANT, "try", "r", BudgetAmounts())
    reserve(store, cost=MAX_BUDGET_INTEGER)
    with pytest.raises(BudgetReservationRejected, match="cost_units"):
        reserve(store, key="next", cost=1)
    assert store.get_account(TENANT, "r").reserved.cost_units == MAX_BUDGET_INTEGER


def test_concurrency_has_no_implicit_release(tmp_path):
    store = build_store(tmp_path / "budget.sqlite", constrained="a", concurrent_limit=1)
    reserve(store, cost=0)
    with pytest.raises(BudgetReservationRejected, match="concurrent"):
        reserve(store, key="next", cost=0)
    assert store.get_account(TENANT, "a").reserved.cost_units == 0
    with store._connection(write=True) as db:
        db.execute("UPDATE budget_reservations SET state = 'outcome_unknown'")
    with pytest.raises(BudgetReservationRejected, match="concurrent"):
        reserve(store, key="later", cost=0)


def _reserve_in_process(path, key, ready, start, results):
    store = SQLiteBudgetStore(path)
    ready.put(key)
    if not start.wait(15):
        raise TimeoutError("concurrency test did not release the process")
    try:
        result = reserve(store, key=key)
    except BudgetReservationRejected as error:
        results.put(error.dimension)
    else:
        results.put(result.reservation_id)


@pytest.mark.parametrize("same_id", [False, True])
def test_processes_compete_or_replay_one_reservation(tmp_path, same_id):
    path = tmp_path / "budget.sqlite"
    store = build_store(path, constrained="u", limits=BudgetUsage(cost_units=4))
    context = multiprocessing.get_context("spawn")
    ready = context.Queue()
    results = context.Queue()
    start = context.Event()
    keys = ("first", "first" if same_id else "second")
    processes = [
        context.Process(target=_reserve_in_process, args=(path, key, ready, start, results))
        for key in keys
    ]
    try:
        for process in processes:
            process.start()
        assert sorted(ready.get(timeout=15) for _ in processes) == sorted(keys)
        start.set()
        outcomes = [results.get(timeout=15) for _ in processes]
        for process in processes:
            process.join(10)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(5)
        ready.close()
        results.close()
    if same_id:
        assert outcomes == ["first", "first"]
    else:
        assert outcomes.count("cost_units") == 1
        assert any(key in outcomes for key in keys)
    assert len(store.list_pending(TENANT)) == 1
    assert all(store.get_account(TENANT, key).reserved.cost_units == 4 for key in PATH)


@pytest.mark.parametrize("boundary", ["before", "during", "after"])
def test_process_exit_across_commit_boundary(tmp_path, boundary):
    path = tmp_path / "budget.sqlite"
    store = build_store(path)
    child = subprocess.run(
        [sys.executable, "-c", """
import os
import sys
from contextlib import contextmanager
from agent_engineering.budget_models import BudgetAmounts, BudgetReadScope
from agent_engineering.budget_store import SQLiteBudgetStore

path, boundary = sys.argv[1:]


class CrashStore(SQLiteBudgetStore):
    armed = False

    @contextmanager
    def _connection(self, **kwargs):
        with super()._connection(**kwargs) as connection:
            if self.armed and boundary == "during":
                def crash_after_first_projection(sql):
                    if "INSERT INTO budget_events" in sql:
                        os._exit(73)
                connection.set_trace_callback(crash_after_first_projection)
            yield connection


store = CrashStore(path)
store.armed = True
if boundary == "before":
    os._exit(73)
store.reserve(BudgetReadScope("t"), "try", "r", BudgetAmounts(1, 2, 3, 4), run_id="subject")
if boundary == "after":
    os._exit(73)
""", str(path), boundary],
        capture_output=True, text=True, timeout=15,
    )
    assert child.returncode == 73, child.stderr
    committed = boundary == "after"
    assert (store.get_reservation(TENANT, "try") is not None) is committed
    assert len(store.list_events(TENANT)) == (8 if committed else 4)
    assert all(store.get_account(TENANT, key).reserved.cost_units == 4 * committed for key in PATH)
    reserve(store)
    assert len(store.list_events(TENANT)) == 8


def test_v2_migration_rollback_keeps_existing_budget_objects(tmp_path, monkeypatch):
    from agent_engineering import budget_store

    path = tmp_path / "v2.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        for sql in (*budget_store._SCHEMA, budget_store._SETTLEMENT_MIGRATION):
            db.execute(sql)
        db.execute("INSERT INTO budget_schema VALUES (1, 2)")
    with monkeypatch.context() as patch:
        plans = dict(budget_store._MIGRATIONS)
        plans[2] = (*plans[2], "INVALID MIGRATION")
        patch.setattr(budget_store, "_MIGRATIONS", plans)
        with pytest.raises(sqlite3.OperationalError):
            SQLiteBudgetStore(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT version FROM budget_schema").fetchone() == (2,)
        names = {row[1] for row in db.execute("PRAGMA table_info(budget_accounts)")}
        assert "concurrent_limit" not in names
        assert db.execute(
            "SELECT name FROM sqlite_schema WHERE name = 'budget_reservation_rejections'",
        ).fetchone() is None
    assert SQLiteBudgetStore(path).initialize() == SCHEMA_VERSION



def test_sqlite_lock_retries_are_bounded_and_recover(tmp_path, monkeypatch):
    from agent_engineering import budget_store

    path = tmp_path / "budget.sqlite"
    store = build_store(path)
    with closing(sqlite3.connect(path)) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError) as failure:
            reserve(store)
        assert failure.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
        assert store.get_reservation(TENANT, "try") is None

        attempts = []
        def unlock_after_wait(seconds):
            attempts.append(seconds)
            blocker.rollback()

        monkeypatch.setattr(budget_store.time, "sleep", unlock_after_wait)
        assert reserve(store).reservation_id == "try"
        assert attempts == [0.02]
    assert len(store.list_events(TENANT)) == 8
