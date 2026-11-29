from __future__ import annotations

import sqlite3

import pytest

from agent_engineering.queue import QueueTaskStatus, RunQueueConflict, SQLiteRunQueue
from agent_engineering.task_execution import SQLiteTaskLeaseStore
from agent_engineering.tracing import SQLiteTraceStore, TraceConflict, TraceSpan
from agent_engineering.worker import SQLiteWorkerLeaseStore


class TrackingConnection(sqlite3.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.was_closed = False

    def close(self) -> None:
        self.was_closed = True
        super().close()


def _track_connections(monkeypatch) -> list[TrackingConnection]:
    connections: list[TrackingConnection] = []
    original_connect = sqlite3.connect

    def tracked_connect(*args, **kwargs):
        kwargs["factory"] = TrackingConnection
        connection = original_connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", tracked_connect)
    return connections


def _assert_all_connections_closed(connections: list[TrackingConnection]) -> None:
    assert connections
    assert all(connection.was_closed for connection in connections)


def test_trace_store_closes_connections_for_all_operations(tmp_path, monkeypatch) -> None:
    connections = _track_connections(monkeypatch)
    store = SQLiteTraceStore(tmp_path / "traces.sqlite3")
    span = TraceSpan.create(
        trace_id="trace",
        name="root",
        started_at="2026-01-01T00:00:00+00:00",
        ended_at="2026-01-01T00:00:01+00:00",
    )

    store.append(span)
    with pytest.raises(TraceConflict):
        store.append(span)
    assert store.get_trace("trace") == (span,)
    assert store.delete_before("2026-01-02T00:00:00+00:00") == 1
    assert store.delete_trace("trace") == 0

    _assert_all_connections_closed(connections)


def test_worker_lease_store_closes_connections_on_success_and_early_return(
    tmp_path, monkeypatch
) -> None:
    connections = _track_connections(monkeypatch)
    store = SQLiteWorkerLeaseStore(tmp_path / "worker.sqlite3")

    lease = store.acquire("run", "worker-a", 30, now=100)
    assert lease is not None
    assert store.acquire("run", "worker-b", 30, now=101) is None
    renewed = store.renew(lease, 30, now=102)
    assert renewed is not None
    assert store.load("run") == renewed
    assert store.release(renewed)

    _assert_all_connections_closed(connections)


def test_run_queue_closes_connections_across_queue_lifecycle(tmp_path, monkeypatch) -> None:
    connections = _track_connections(monkeypatch)
    queue = SQLiteRunQueue(tmp_path / "queue.sqlite3")

    submitted = queue.submit("run", "hello", max_attempts=2, now=100)
    assert queue.submit("run", "hello", max_attempts=2, now=100) == submitted
    with pytest.raises(RunQueueConflict):
        queue.submit("run", "different", max_attempts=2, now=100)
    claimed = queue.claim("worker", 30, now=100)
    assert claimed is not None
    renewed = queue.renew(claimed, 30, now=101)
    assert renewed is not None
    retried = queue.retry(renewed, "temporary", delay_seconds=0, now=102)
    assert retried.status == QueueTaskStatus.PENDING

    claimed_again = queue.claim("worker", 30, now=103)
    assert claimed_again is not None
    dead = queue.dead_letter(claimed_again, "permanent", now=104)
    assert dead.status == QueueTaskStatus.DEAD
    assert queue.load("run") == dead
    assert queue.list_dead_letters() == [dead]

    _assert_all_connections_closed(connections)


def test_task_lease_store_closes_connections_on_success_and_early_return(
    tmp_path, monkeypatch
) -> None:
    connections = _track_connections(monkeypatch)
    store = SQLiteTaskLeaseStore(tmp_path / "task-leases.sqlite3")

    lease = store.acquire("plan", "task", "worker-a", 30, now=100)
    assert lease is not None
    assert store.acquire("plan", "task", "worker-b", 30, now=101) is None
    renewed = store.renew(lease, 30, now=102)
    assert renewed is not None
    assert store.is_current(renewed, now=103)
    assert store.release(renewed)

    _assert_all_connections_closed(connections)
