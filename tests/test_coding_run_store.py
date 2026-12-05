from dataclasses import replace
from datetime import UTC, datetime

import pytest

from agent_engineering.coding_plan import (
    CodingPlanProposal,
    CodingTaskRequest,
    TaskWriteScope,
)
from agent_engineering.coding_run_store import (
    CodingRunLeaseRejected,
    CodingRunStoreConflict,
    SQLiteCodingRunStore,
)
from agent_engineering.durable_coding import (
    CodingOperationKind,
    CodingOperationRecord,
    CodingOperationStatus,
    CodingRunRecord,
    CodingRunStatus,
)
from agent_engineering.task_planning import Task, TaskPlan
from agent_engineering.worker import SQLiteWorkerLeaseStore

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def make_run(run_id="run-1"):
    request = CodingTaskRequest("repo-1", "Implement a feature", "Bounded context")
    return CodingRunRecord(
        run_id=run_id,
        repository_id="repo-1",
        request=request,
        proposal=None,
        approval=None,
        status=CodingRunStatus.QUEUED,
        phase="queued",
        version=0,
        created_at=NOW,
        updated_at=NOW,
    )


def make_operation(operation_id="op-1", run_id="run-1", sequence=1):
    return CodingOperationRecord(
        operation_id=operation_id,
        run_id=run_id,
        task_id="task-1",
        kind=CodingOperationKind.PATCH_GENERATION,
        sequence=sequence,
        status=CodingOperationStatus.INTENT,
        input_fingerprint="sha256:input",
        result_json=None,
        version=0,
        created_at=NOW,
        updated_at=NOW,
    )


def stores(tmp_path):
    database = tmp_path / "coding.sqlite"
    leases = SQLiteWorkerLeaseStore(database)
    coding = SQLiteCodingRunStore(database)
    return leases, coding


def acquire(leases, run_id="run-1", owner="worker-a", now=100):
    lease = leases.acquire(run_id, owner, 10, now=now)
    assert lease is not None
    return lease


def test_create_and_load_run_round_trip(tmp_path):
    _, store = stores(tmp_path)
    record = make_run()
    assert store.create_run(record) == record
    assert store.load_run(record.run_id) == record


def test_same_run_id_and_request_is_idempotent(tmp_path):
    _, store = stores(tmp_path)
    record = make_run()
    store.create_run(record)
    assert store.create_run(record) == record
    assert store.load_run(record.run_id) == record


def test_idempotent_create_remains_safe_while_run_is_leased(tmp_path):
    leases, store = stores(tmp_path)
    record = make_run()
    store.create_run(record)
    acquire(leases)
    assert store.create_run(record) == record


def test_same_run_id_with_different_request_is_rejected(tmp_path):
    _, store = stores(tmp_path)
    store.create_run(make_run())
    request = CodingTaskRequest("repo-1", "A different goal", "Bounded context")
    conflicting = CodingRunRecord(
        run_id="run-1", repository_id="repo-1", request=request,
        proposal=None, approval=None, status=CodingRunStatus.QUEUED,
        phase="queued", version=0, created_at=NOW, updated_at=NOW,
    )
    with pytest.raises(CodingRunStoreConflict, match="different request"):
        store.create_run(conflicting)
    assert store.load_run("run-1").request.goal == "Implement a feature"


def test_run_update_requires_current_lease_and_expected_version(tmp_path):
    leases, store = stores(tmp_path)
    store.create_run(make_run())
    lease = acquire(leases)
    next_record = make_run().transition(CodingRunStatus.PREPARING, now=NOW)
    committed = store.save_run_fenced(
        next_record, lease, expected_version=0, now=105
    )
    assert committed.version == 1
    assert store.load_run("run-1") == committed
    with pytest.raises(CodingRunStoreConflict, match="stale coding run"):
        store.save_run_fenced(
            next_record, lease, expected_version=0, now=105
        )


def test_store_rejects_run_state_transition_bypassing_contract(tmp_path):
    leases, store = stores(tmp_path)
    initial = make_run()
    store.create_run(initial)
    lease = acquire(leases)
    proposal = CodingPlanProposal(
        request=initial.request,
        plan=TaskPlan(
            plan_id="plan-1",
            goal=initial.request.goal,
            tasks=(
                Task(
                    "task-1",
                    "Implement",
                    "Implement the requested feature",
                    acceptance_criteria=("Feature is implemented",),
                ),
            ),
        ),
        write_scopes=(TaskWriteScope("task-1", ("src/app.py",)),),
        permitted_validation_profiles=("pytest",),
    )
    forged = CodingRunRecord(
        run_id=initial.run_id,
        repository_id=initial.repository_id,
        request=initial.request,
        proposal=proposal,
        approval=None,
        status=CodingRunStatus.AWAITING_APPROVAL,
        phase="awaiting_approval",
        version=1,
        created_at=initial.created_at,
        updated_at=NOW,
    )
    with pytest.raises(CodingRunStoreConflict, match="invalid persisted run transition"):
        store.save_run_fenced(forged, lease, expected_version=0, now=105)
    assert store.load_run(initial.run_id) == initial


def test_initial_run_cannot_be_created_under_an_active_lease(tmp_path):
    leases, store = stores(tmp_path)
    acquire(leases, now=9_999_999_999)
    with pytest.raises(CodingRunLeaseRejected, match="active"):
        store.create_run(make_run())


def test_stale_fencing_token_cannot_write_after_takeover(tmp_path):
    leases, store = stores(tmp_path)
    store.create_run(make_run())
    stale = acquire(leases, now=100)
    replacement = acquire(leases, owner="worker-b", now=111)
    assert replacement.fencing_token > stale.fencing_token
    next_record = make_run().transition(CodingRunStatus.PREPARING, now=NOW)
    with pytest.raises(CodingRunLeaseRejected, match="not current"):
        store.save_run_fenced(next_record, stale, expected_version=0, now=112)
    assert store.load_run("run-1").version == 0


def test_expired_lease_cannot_write(tmp_path):
    leases, store = stores(tmp_path)
    store.create_run(make_run())
    lease = acquire(leases, now=100)
    next_record = make_run().transition(CodingRunStatus.PREPARING, now=NOW)
    with pytest.raises(CodingRunLeaseRejected):
        store.save_run_fenced(next_record, lease, expected_version=0, now=110)


def test_operation_journal_is_fenced_and_ordered(tmp_path):
    leases, store = stores(tmp_path)
    store.create_run(make_run())
    lease = acquire(leases)
    first = make_operation(sequence=2)
    second = make_operation("op-2", sequence=1)
    store.create_operation_fenced(first, lease, now=105)
    store.create_operation_fenced(second, lease, now=105)
    started = first.transition(CodingOperationStatus.STARTED, now=NOW)
    store.save_operation_fenced(started, lease, expected_version=0, now=105)
    assert store.load_operation("op-1") == started
    assert [item.operation_id for item in store.list_operations("run-1")] == [
        "op-2", "op-1"
    ]


def test_same_operation_id_and_fingerprint_is_idempotent(tmp_path):
    leases, store = stores(tmp_path)
    store.create_run(make_run())
    lease = acquire(leases)
    operation = make_operation()
    store.create_operation_fenced(operation, lease, now=105)
    started = operation.transition(CodingOperationStatus.STARTED, now=NOW)
    store.save_operation_fenced(started, lease, expected_version=0, now=105)
    assert store.create_operation_fenced(operation, lease, now=105) == started


@pytest.mark.parametrize(
    "invalid",
    (
        replace(make_operation(), status=CodingOperationStatus.STARTED),
        replace(make_operation(), result_json='{"premature": true}'),
    ),
)
def test_new_operation_must_persist_intent_without_result(tmp_path, invalid):
    leases, store = stores(tmp_path)
    store.create_run(make_run())
    lease = acquire(leases)
    with pytest.raises(CodingRunStoreConflict, match="must be an intent"):
        store.create_operation_fenced(invalid, lease, now=105)
    assert store.load_operation(invalid.operation_id) is None


def test_duplicate_operation_sequence_is_rejected(tmp_path):
    leases, store = stores(tmp_path)
    store.create_run(make_run())
    lease = acquire(leases)
    store.create_operation_fenced(make_operation(), lease, now=105)
    with pytest.raises(CodingRunStoreConflict, match="sequence"):
        store.create_operation_fenced(
            make_operation("op-duplicate", sequence=1), lease, now=105
        )


def test_operation_write_rejects_stale_lease(tmp_path):
    leases, store = stores(tmp_path)
    store.create_run(make_run())
    stale = acquire(leases, now=100)
    operation = make_operation()
    store.create_operation_fenced(operation, stale, now=105)
    acquire(leases, owner="worker-b", now=111)
    started = operation.transition(CodingOperationStatus.STARTED, now=NOW)
    with pytest.raises(CodingRunLeaseRejected):
        store.save_operation_fenced(started, stale, expected_version=0, now=112)
    assert store.load_operation("op-1") == operation
