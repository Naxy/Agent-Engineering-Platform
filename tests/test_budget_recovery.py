import multiprocessing
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest
from test_budget_reservation import PATH, build_store
from test_budget_store import OTHER, TENANT

from agent_engineering.budget_models import (
    BudgetAmounts,
    BudgetEventType,
    BudgetUsage,
    ReservationState,
    SettlementSource,
)
from agent_engineering.budget_store import BudgetConflictError, SQLiteBudgetStore
from agent_engineering.checkpoint import CheckpointLeaseRejected
from agent_engineering.execution import tool_ledger_worker_lease
from agent_engineering.worker import SQLiteWorkerLeaseStore


def _age(store, *reservation_ids):
    old = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    with store._connection(write=True) as db:
        db.executemany(
            "UPDATE budget_reservations SET created_at = ?, updated_at = ?"
            " WHERE reservation_id = ?",
            ((old, old, key) for key in reservation_ids),
        )


def _cutoff():
    return datetime.now(UTC) - timedelta(hours=1)


def test_discovery_scope_cursor_and_safe_classification(tmp_path):
    store = build_store(tmp_path / "budget.sqlite")
    for key in ("a-unused", "b-dispatched", "c-fresh", "d-legacy"):
        store.reserve(TENANT, key, "r", BudgetAmounts(1, 0, 0, 4))
    store.begin_dispatch(TENANT, "b-dispatched", operation_id="dispatch")
    _age(store, "a-unused", "b-dispatched", "d-legacy")
    with store._connection(write=True) as db:
        # A v3 reservation has the v4 migration's default tracking value of zero.
        db.execute(
            """INSERT INTO budget_reservations (
                   reservation_id, tenant_account_id, fingerprint, state, amount_model_requests,
                   amount_input_tokens, amount_output_tokens, amount_cost_units,
                   version, created_at, updated_at
               ) SELECT 'legacy', tenant_account_id, fingerprint, state, amount_model_requests,
                        amount_input_tokens, amount_output_tokens, amount_cost_units,
                        version, created_at, updated_at
                   FROM budget_reservations WHERE reservation_id = 'd-legacy'""",
        )
        db.execute(
            """INSERT INTO budget_reservation_accounts (
                   tenant_account_id, reservation_id, position, account_id
               ) SELECT tenant_account_id, 'legacy', position, account_id
                   FROM budget_reservation_accounts WHERE reservation_id = 'd-legacy'""",
        )
        db.execute(
            """UPDATE budget_accounts SET reserved_model_requests = reserved_model_requests + 1,
               reserved_cost_units = reserved_cost_units + 4""",
        )
    cutoff = _cutoff()
    first, = store.list_recovery_candidates(TENANT, older_than=cutoff, limit=1)
    assert first.reservation.reservation_id == "a-unused" and first.can_release_unused
    more = store.list_recovery_candidates(
        TENANT, older_than=cutoff, after_id=first.reservation.reservation_id,
    )
    assert [(item.reservation.reservation_id, item.can_release_unused) for item in more] == [
        ("b-dispatched", False), ("d-legacy", True), ("legacy", False),
    ]
    assert store.list_recovery_candidates(OTHER, older_than=cutoff) == ()
    for blocked in ("b-dispatched", "c-fresh", "legacy"):
        with pytest.raises(BudgetConflictError):
            store.recover_unused(TENANT, blocked, operation_id="blocked", older_than=cutoff)
    with pytest.raises(BudgetConflictError):
        store.recover_unused(OTHER, "a-unused", operation_id="foreign", older_than=cutoff)
    released = store.recover_unused(TENANT, "a-unused", operation_id="recover", older_than=cutoff)
    assert released.state is ReservationState.RELEASED
    assert store.recover_unused(
        TENANT, "a-unused", operation_id="recover", older_than=cutoff,
    ) == released
    with pytest.raises(BudgetConflictError):
        store.recover_unused(
            TENANT, "a-unused", operation_id="recover", older_than=cutoff + timedelta(seconds=1),
        )
    for bad in (datetime.now(), datetime.now(UTC) + timedelta(days=1)):
        with pytest.raises(ValueError):
            store.list_recovery_candidates(TENANT, older_than=bad)


def test_live_worker_after_discovery_is_rechecked_and_stale_worker_cannot_write(tmp_path):
    path = tmp_path / "budget.sqlite"
    store = build_store(path)
    store.reserve(TENANT, "attempt", "r", BudgetAmounts(1, 0, 0, 4), run_id="subject")
    _age(store, "attempt")
    cutoff = _cutoff()
    assert store.list_recovery_candidates(TENANT, older_than=cutoff) == ()
    with pytest.raises(CheckpointLeaseRejected, match="same-database"):
        store.recover_unused(TENANT, "attempt", operation_id="recover", older_than=cutoff)
    leases = SQLiteWorkerLeaseStore(path)
    now = time.time()
    stale = leases.acquire("subject", "stale", 5, now=now - 30)
    candidate, = store.list_recovery_candidates(TENANT, older_than=cutoff)
    assert candidate.can_release_unused
    owner = leases.acquire("subject", "replacement", 30, now=now)
    assert store.list_recovery_candidates(TENANT, older_than=cutoff) == ()
    with pytest.raises(CheckpointLeaseRejected):
        store.recover_unused(TENANT, "attempt", operation_id="recover", older_than=cutoff)
    with tool_ledger_worker_lease(str(path), stale), pytest.raises(CheckpointLeaseRejected):
        store.recover_unused(TENANT, "attempt", operation_id="recover", older_than=cutoff)
    with tool_ledger_worker_lease(str(path), owner):
        result = store.recover_unused(TENANT, "attempt", operation_id="recover", older_than=cutoff)
    assert result.state is ReservationState.RELEASED
    assert all(store.get_account(TENANT, key).reserved == BudgetAmounts() for key in PATH)


def test_dispatched_expired_lease_holds_capacity_until_verified_settlement(tmp_path):
    path = tmp_path / "budget.sqlite"
    store = build_store(path)
    leases = SQLiteWorkerLeaseStore(path)
    store.reserve(TENANT, "used", "r", BudgetAmounts(1, 0, 0, 4), run_id="subject")
    lease = leases.acquire("subject", "owner", 30)
    with tool_ledger_worker_lease(str(path), lease):
        store.begin_dispatch(TENANT, "used", operation_id="dispatch")
    leases.release(lease)
    _age(store, "used")
    cutoff = _cutoff()
    candidate, = store.list_recovery_candidates(TENANT, older_than=cutoff)
    assert not candidate.can_release_unused
    with pytest.raises(BudgetConflictError):
        store.recover_unused(TENANT, "used", operation_id="unsafe", older_than=cutoff)
    assert store.get_account(TENANT, "t").reserved.cost_units == 4
    store.settle(
        TENANT, "used", BudgetUsage(1, 0, 0, 3), operation_id="provider-receipt",
        source=SettlementSource.RECONCILIATION,
    )
    assert store.list_recovery_candidates(TENANT, older_than=cutoff) == ()
    assert store.get_account(TENANT, "t").committed.cost_units == 3


def test_process_exit_after_dispatch_keeps_evidence_and_hold(tmp_path):
    path = tmp_path / "budget.sqlite"
    store = build_store(path)
    child = subprocess.run(
        [sys.executable, "-c", """
import os
import sys
from agent_engineering.budget_models import BudgetAmounts, BudgetReadScope
from agent_engineering.budget_store import SQLiteBudgetStore
store = SQLiteBudgetStore(sys.argv[1])
scope = BudgetReadScope("t")
store.reserve(scope, "lost", "r", BudgetAmounts(1, 0, 0, 7))
assert store.begin_dispatch(scope, "lost", operation_id="dispatch")
os._exit(73)
""", str(path)], capture_output=True, timeout=15,
    )
    assert child.returncode == 73, child.stderr
    _age(store, "lost")
    item, = store.list_recovery_candidates(TENANT, older_than=_cutoff())
    assert not item.can_release_unused
    assert item.reservation.state is ReservationState.OUTCOME_UNKNOWN
    assert not store.begin_dispatch(TENANT, "lost", operation_id="dispatch")
    with pytest.raises(BudgetConflictError):
        store.recover_unused(TENANT, "lost", operation_id="repair", older_than=_cutoff())
    assert all(store.get_account(TENANT, key).reserved.cost_units == 7 for key in PATH)


def _recover_competing(path, cutoff, start, results):
    store = SQLiteBudgetStore(path)
    if not start.wait(15):
        raise TimeoutError("recovery start gate timed out")
    record = store.recover_unused(TENANT, "crash", operation_id="repair", older_than=cutoff)
    results.put((record.version, record.state))


def test_crash_after_reservation_and_two_processes_recover_once(tmp_path):
    path = tmp_path / "budget.sqlite"
    store = build_store(path)
    child = subprocess.run(
        [sys.executable, "-c", """
import os
import sys
from agent_engineering.budget_models import BudgetAmounts, BudgetReadScope
from agent_engineering.budget_store import SQLiteBudgetStore
SQLiteBudgetStore(sys.argv[1]).reserve(BudgetReadScope("t"), "crash", "r", BudgetAmounts(1,0,0,4))
os._exit(73)
""", str(path)], capture_output=True, timeout=15,
    )
    assert child.returncode == 73, child.stderr
    _age(store, "crash")
    ctx = multiprocessing.get_context("spawn")
    start, results = ctx.Event(), ctx.Queue()
    cutoff = _cutoff()
    processes = [
        ctx.Process(target=_recover_competing, args=(path, cutoff, start, results))
        for _ in range(2)
    ]
    try:
        for process in processes:
            process.start()
        start.set()
        assert [results.get(timeout=15) for _ in processes] == [
            (2, ReservationState.RELEASED), (2, ReservationState.RELEASED),
        ]
        for process in processes:
            process.join(10)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(5)
        results.close()
    assert all(store.get_account(TENANT, key).reserved == BudgetAmounts() for key in PATH)
    assert [event.event_type for event in store.list_events(TENANT)].count(
        BudgetEventType.RELEASE,
    ) == 4
