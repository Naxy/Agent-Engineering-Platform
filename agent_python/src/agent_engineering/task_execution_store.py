"""Transactional SQLite store for task plans and fenced execution leases.

Use one instance as both TaskPlanStore and TaskLeaseStore to make task
claiming and result finalization atomic with lease ownership checks.
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from agent_engineering.task_execution import TaskLease, TaskLeaseLost
from agent_engineering.task_planning import (
    TaskPlan,
    TaskPlanConflict,
    TaskStatus,
)


class SQLiteTaskExecutionStore:
    """Unified single-host store with atomic claim and fenced finalization."""

    def __init__(self, database: str | Path, *, read_only: bool = False) -> None:
        self.database = str(database)
        self._read_only = read_only
        if read_only:
            return
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS task_plans (
                    plan_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    plan_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS task_plan_registrations (
                    plan_id TEXT PRIMARY KEY REFERENCES task_plans(plan_id),
                    input_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS task_leases (
                    plan_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    fencing_token INTEGER NOT NULL,
                    PRIMARY KEY(plan_id, task_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS task_lease_fences (
                    plan_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    fencing_token INTEGER NOT NULL,
                    PRIMARY KEY(plan_id, task_id)
                )
                """
            )
            connection.execute(
                """
                INSERT INTO task_lease_fences(plan_id, task_id, fencing_token)
                SELECT plan_id, task_id, fencing_token FROM task_leases WHERE 1
                ON CONFLICT(plan_id, task_id) DO UPDATE SET
                    fencing_token=MAX(
                        task_lease_fences.fencing_token,
                        excluded.fencing_token
                    )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        database = self.database
        if self._read_only:
            database = f"{Path(database).resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(database, timeout=10.0, uri=self._read_only)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """Commit/rollback and always close a short-lived SQLite connection.

        sqlite3.Connection.__exit__ handles transaction completion but does
        not close the connection. Explicit close is required for Windows to
        release the database file before temporary-directory cleanup.
        """
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    # TaskPlanStore
    def save(self, plan: TaskPlan, *, expected_version: int | None = None) -> TaskPlan:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT version FROM task_plans WHERE plan_id=?", (plan.plan_id,)
            ).fetchone()
            actual = int(row["version"]) if row else 0
            expected = plan.version if expected_version is None else expected_version
            if expected != actual:
                raise TaskPlanConflict(
                    f"stale task plan {plan.plan_id}: expected {expected}, actual {actual}"
                )
            committed = replace(plan, version=actual + 1)
            self._save_in_transaction(connection, committed)
            return committed

    def load(self, plan_id: str) -> TaskPlan | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT plan_json FROM task_plans WHERE plan_id=?", (plan_id,)
            ).fetchone()
        if row is None:
            return None
        return TaskPlan.from_dict(json.loads(row["plan_json"]))

    def register_plan(self, template: TaskPlan, input_json: str) -> None:
        """Atomically bind immutable admission data to a plan and preserve its progress."""
        if template.version != 0 or any(
            task.status is not TaskStatus.PENDING for task in template.tasks
        ):
            raise ValueError("plan registration requires an unexecuted version-zero template")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT plan_json FROM task_plans WHERE plan_id=?", (template.plan_id,)
            ).fetchone()
            registration = connection.execute(
                "SELECT input_json FROM task_plan_registrations WHERE plan_id=?",
                (template.plan_id,),
            ).fetchone()
            if row is None:
                if registration is not None:
                    raise TaskPlanConflict("registered task plan is unavailable")
                self._save_in_transaction(connection, replace(template, version=1))
            elif not template.has_same_definition(TaskPlan.from_dict(json.loads(row["plan_json"]))):
                raise TaskPlanConflict("registered plan differs from the persisted task definition")

            if registration is None:
                connection.execute(
                    "INSERT INTO task_plan_registrations(plan_id, input_json) VALUES (?, ?)",
                    (template.plan_id, input_json),
                )
            elif registration["input_json"] != input_json:
                raise TaskPlanConflict("plan ID is already bound to different registration inputs")

    def load_registered_plan(self, plan_id: str) -> tuple[TaskPlan, str] | None:
        """Read the current execution state and its admission data in one snapshot."""
        with self._connection() as connection:
            return self._registered_plan(connection, plan_id)

    def load_registered_plan_with_leases(
        self, plan_id: str
    ) -> tuple[TaskPlan, str, dict[str, float]] | None:
        """Read task progress and lease expirations from the same SQLite snapshot."""
        with self._connection() as connection:
            connection.execute("BEGIN")
            registered = self._registered_plan(connection, plan_id)
            if registered is None:
                return None
            rows = connection.execute(
                "SELECT task_id, expires_at FROM task_leases WHERE plan_id=?", (plan_id,)
            ).fetchall()
        return (*registered, {row["task_id"]: float(row["expires_at"]) for row in rows})

    @staticmethod
    def _registered_plan(
        connection: sqlite3.Connection, plan_id: str
    ) -> tuple[TaskPlan, str] | None:
        row = connection.execute(
            """
            SELECT task_plans.plan_json, task_plan_registrations.input_json
            FROM task_plan_registrations
            LEFT JOIN task_plans USING (plan_id)
            WHERE task_plan_registrations.plan_id=?
            """,
            (plan_id,),
        ).fetchone()
        if row is None:
            return None
        if row["plan_json"] is None:
            raise TaskPlanConflict("registered task plan is unavailable")
        return TaskPlan.from_dict(json.loads(row["plan_json"])), row["input_json"]

    @staticmethod
    def _save_in_transaction(
        connection: sqlite3.Connection, plan: TaskPlan
    ) -> None:
        payload = json.dumps(
            plan.to_dict(), ensure_ascii=False, separators=(",", ":")
        )
        connection.execute(
            """
            INSERT INTO task_plans(plan_id, version, plan_json)
            VALUES (?, ?, ?)
            ON CONFLICT(plan_id) DO UPDATE SET
                version=excluded.version, plan_json=excluded.plan_json
            """,
            (plan.plan_id, plan.version, payload),
        )

    # TaskLeaseStore
    def acquire(
        self,
        plan_id: str,
        task_id: str,
        owner_id: str,
        lease_seconds: float,
        *,
        now: float | None = None,
    ) -> TaskLease | None:
        _validate_request(plan_id, task_id, owner_id, lease_seconds)
        timestamp = _timestamp(now)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM task_leases WHERE plan_id=? AND task_id=?",
                (plan_id, task_id),
            ).fetchone()
            if row is not None and float(row["expires_at"]) > timestamp:
                return None
            token = self._next_fencing_token(connection, plan_id, task_id)
            lease = TaskLease(
                plan_id, task_id, owner_id, timestamp + lease_seconds, token
            )
            self._write_lease(connection, lease)
            return lease

    def renew(
        self,
        lease: TaskLease,
        lease_seconds: float,
        *,
        now: float | None = None,
    ) -> TaskLease | None:
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be finite and positive")
        timestamp = _timestamp(now)
        renewed = TaskLease(
            lease.plan_id, lease.task_id, lease.owner_id,
            timestamp + lease_seconds, lease.fencing_token,
        )
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE task_leases SET expires_at=?
                WHERE plan_id=? AND task_id=? AND owner_id=?
                  AND fencing_token=? AND expires_at=? AND expires_at>?
                """,
                (
                    renewed.expires_at, lease.plan_id, lease.task_id,
                    lease.owner_id, lease.fencing_token, lease.expires_at, timestamp,
                ),
            )
            return renewed if cursor.rowcount == 1 else None

    def is_current(self, lease: TaskLease, *, now: float | None = None) -> bool:
        timestamp = _timestamp(now)
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM task_leases
                WHERE plan_id=? AND task_id=? AND owner_id=?
                  AND fencing_token=? AND expires_at=? AND expires_at>?
                """,
                (
                    lease.plan_id, lease.task_id, lease.owner_id,
                    lease.fencing_token, lease.expires_at, timestamp,
                ),
            ).fetchone()
        return row is not None

    def release(self, lease: TaskLease) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                DELETE FROM task_leases
                WHERE plan_id=? AND task_id=? AND owner_id=?
                  AND fencing_token=? AND expires_at=?
                """,
                (
                    lease.plan_id, lease.task_id, lease.owner_id,
                    lease.fencing_token, lease.expires_at,
                ),
            )
            return cursor.rowcount == 1

    def claim_task(
        self,
        plan_id: str,
        task_id: str,
        owner_id: str,
        lease_seconds: float,
        *,
        now: float | None = None,
    ) -> tuple[TaskPlan, TaskLease] | None:
        """Atomically acquire a lease and transition a ready task to RUNNING."""
        _validate_request(plan_id, task_id, owner_id, lease_seconds)
        timestamp = _timestamp(now)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            plan_row = connection.execute(
                "SELECT plan_json FROM task_plans WHERE plan_id=?", (plan_id,)
            ).fetchone()
            if plan_row is None:
                raise KeyError(f"unknown task plan: {plan_id}")
            plan = TaskPlan.from_dict(json.loads(plan_row["plan_json"]))
            task = plan._get_task(task_id)
            lease_row = connection.execute(
                "SELECT * FROM task_leases WHERE plan_id=? AND task_id=?",
                (plan_id, task_id),
            ).fetchone()
            if lease_row is not None and float(lease_row["expires_at"]) > timestamp:
                return None
            if task.status not in (TaskStatus.PENDING, TaskStatus.RUNNING):
                return None
            if task.status == TaskStatus.RUNNING:
                plan = plan.reset_running_task(task_id)
            if plan._get_task(task_id) not in plan.ready_tasks:
                return None
            token = self._next_fencing_token(connection, plan_id, task_id)
            lease = TaskLease(
                plan_id, task_id, owner_id, timestamp + lease_seconds, token
            )
            plan = plan.start_task(task_id)
            committed = replace(plan, version=plan.version + 1)
            self._save_in_transaction(connection, committed)
            self._write_lease(connection, lease)
            return committed, lease

    def finalize_task(
        self,
        lease: TaskLease,
        *,
        result: str | None = None,
        error: str | None = None,
        now: float | None = None,
    ) -> TaskPlan:
        """Atomically verify the live lease, persist the outcome, and release it."""
        timestamp = _timestamp(now)
        if (result is None) == (error is None):
            raise ValueError("exactly one of result or error must be provided")
        if result is not None and (not isinstance(result, str) or not result.strip()):
            raise ValueError("result must be a non-empty string")
        if error is not None and (not isinstance(error, str) or not error.strip()):
            raise ValueError("error must be a non-empty string")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT 1 FROM task_leases
                WHERE plan_id=? AND task_id=? AND owner_id=?
                  AND fencing_token=? AND expires_at=? AND expires_at>?
                """,
                (
                    lease.plan_id, lease.task_id, lease.owner_id,
                    lease.fencing_token, lease.expires_at, timestamp,
                ),
            ).fetchone()
            if row is None:
                raise TaskLeaseLost("task lease is no longer current at finalization")
            plan_row = connection.execute(
                "SELECT plan_json FROM task_plans WHERE plan_id=?", (lease.plan_id,)
            ).fetchone()
            if plan_row is None:
                raise KeyError(f"unknown task plan: {lease.plan_id}")
            plan = TaskPlan.from_dict(json.loads(plan_row["plan_json"]))
            changed = (
                plan.complete_task(lease.task_id, result)
                if result is not None
                else plan.fail_task(lease.task_id, error)
            )
            committed = replace(changed, version=plan.version + 1)
            self._save_in_transaction(connection, committed)
            deleted = connection.execute(
                """
                DELETE FROM task_leases
                WHERE plan_id=? AND task_id=? AND owner_id=?
                  AND fencing_token=? AND expires_at=?
                """,
                (
                    lease.plan_id, lease.task_id, lease.owner_id,
                    lease.fencing_token, lease.expires_at,
                ),
            )
            if deleted.rowcount != 1:
                raise TaskLeaseLost("task lease changed during finalization")
            return committed

    @staticmethod
    def _next_fencing_token(
        connection: sqlite3.Connection, plan_id: str, task_id: str
    ) -> int:
        row = connection.execute(
            "SELECT fencing_token FROM task_lease_fences WHERE plan_id=? AND task_id=?",
            (plan_id, task_id),
        ).fetchone()
        token = 1 if row is None else int(row["fencing_token"]) + 1
        connection.execute(
            """
            INSERT INTO task_lease_fences(plan_id, task_id, fencing_token)
            VALUES (?, ?, ?)
            ON CONFLICT(plan_id, task_id) DO UPDATE SET
                fencing_token=excluded.fencing_token
            """,
            (plan_id, task_id, token),
        )
        return token

    @staticmethod
    def _write_lease(connection: sqlite3.Connection, lease: TaskLease) -> None:
        connection.execute(
            """
            INSERT INTO task_leases(plan_id, task_id, owner_id, expires_at, fencing_token)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(plan_id, task_id) DO UPDATE SET
                owner_id=excluded.owner_id,
                expires_at=excluded.expires_at,
                fencing_token=excluded.fencing_token
            """,
            (
                lease.plan_id, lease.task_id, lease.owner_id,
                lease.expires_at, lease.fencing_token,
            ),
        )


def _validate_request(
    plan_id: str, task_id: str, owner_id: str, lease_seconds: float
) -> None:
    if (
        not isinstance(plan_id, str) or not plan_id.strip()
        or not isinstance(task_id, str) or not task_id.strip()
        or not isinstance(owner_id, str) or not owner_id.strip()
        or not math.isfinite(lease_seconds) or lease_seconds <= 0
    ):
        raise ValueError(
            "plan_id, task_id, owner_id and finite positive lease_seconds are required"
        )


def _timestamp(now: float | None) -> float:
    value = time.time() if now is None else now
    if not math.isfinite(value):
        raise ValueError("now must be finite")
    return value
