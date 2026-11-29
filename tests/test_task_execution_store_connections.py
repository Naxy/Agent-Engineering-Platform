from __future__ import annotations

import sqlite3

from agent_engineering.task_execution_store import SQLiteTaskExecutionStore
from agent_engineering.task_planning import Task, TaskPlan


class TrackingConnection(sqlite3.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.was_closed = False

    def close(self) -> None:
        self.was_closed = True
        super().close()


def test_store_closes_every_short_lived_sqlite_connection(tmp_path, monkeypatch) -> None:
    connections: list[TrackingConnection] = []
    original_connect = sqlite3.connect

    def tracked_connect(*args, **kwargs):
        kwargs["factory"] = TrackingConnection
        connection = original_connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", tracked_connect)

    database = tmp_path / "tasks.sqlite3"
    store = SQLiteTaskExecutionStore(database)
    plan = TaskPlan(
        plan_id="plan",
        goal="exercise connection lifecycle",
        tasks=(
            Task(
                task_id="task",
                title="Task",
                description="Test",
                acceptance_criteria=("complete",),
            ),
        ),
    )
    store.save(plan)
    assert store.load("plan") is not None

    claimed = store.claim_task("plan", "task", "worker", 30)
    assert claimed is not None
    _, lease = claimed
    store.finalize_task(lease, result="done")

    assert connections
    assert all(connection.was_closed for connection in connections)
