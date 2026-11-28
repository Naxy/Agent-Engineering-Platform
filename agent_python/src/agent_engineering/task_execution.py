"""Leased execution primitives for dependency-aware task plans.

The plan store and lease store are separate persistence contracts. A lease is
checked immediately before each plan mutation, but the two stores do not share
an atomic transaction; applications must use idempotent executors for external
side effects.
"""
from __future__ import annotations

import math
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from agent_engineering.task_planning import (
    Task,
    TaskPlan,
    TaskPlanConflict,
    TaskPlanStore,
    TaskStatus,
)


@dataclass(frozen=True, slots=True)
class TaskLease:
    plan_id: str
    task_id: str
    owner_id: str
    expires_at: float
    fencing_token: int


class TaskLeaseStore(Protocol):
    def acquire(
        self, plan_id: str, task_id: str, owner_id: str, lease_seconds: float,
        *, now: float | None = None,
    ) -> TaskLease | None: ...

    def renew(
        self, lease: TaskLease, lease_seconds: float, *, now: float | None = None,
    ) -> TaskLease | None: ...

    def is_current(self, lease: TaskLease, *, now: float | None = None) -> bool: ...

    def release(self, lease: TaskLease) -> bool: ...


class TaskLeaseLost(RuntimeError):
    """Raised when a worker can no longer prove ownership of a task."""


class InMemoryTaskLeaseStore:
    """Thread-safe lease store for tests and single-process use."""

    def __init__(self) -> None:
        self._leases: dict[tuple[str, str], TaskLease] = {}
        self._lock = threading.RLock()

    def acquire(
        self, plan_id: str, task_id: str, owner_id: str, lease_seconds: float,
        *, now: float | None = None,
    ) -> TaskLease | None:
        _validate_lease_request(plan_id, task_id, owner_id, lease_seconds)
        timestamp = _timestamp(now)
        key = (plan_id, task_id)
        with self._lock:
            current = self._leases.get(key)
            if current is not None and current.expires_at > timestamp:
                return None
            lease = TaskLease(
                plan_id, task_id, owner_id, timestamp + lease_seconds,
                1 if current is None else current.fencing_token + 1,
            )
            self._leases[key] = lease
            return lease

    def renew(
        self, lease: TaskLease, lease_seconds: float, *, now: float | None = None,
    ) -> TaskLease | None:
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be finite and positive")
        timestamp = _timestamp(now)
        with self._lock:
            if not self._matches(lease, timestamp):
                return None
            renewed = TaskLease(
                lease.plan_id, lease.task_id, lease.owner_id,
                timestamp + lease_seconds, lease.fencing_token,
            )
            self._leases[(lease.plan_id, lease.task_id)] = renewed
            return renewed

    def is_current(self, lease: TaskLease, *, now: float | None = None) -> bool:
        with self._lock:
            return self._matches(lease, _timestamp(now))

    def release(self, lease: TaskLease) -> bool:
        with self._lock:
            current = self._leases.get((lease.plan_id, lease.task_id))
            if current != lease:
                return False
            del self._leases[(lease.plan_id, lease.task_id)]
            return True

    def _matches(self, lease: TaskLease, now: float) -> bool:
        return (
            self._leases.get((lease.plan_id, lease.task_id)) == lease
            and lease.expires_at > now
        )


class SQLiteTaskLeaseStore:
    """SQLite lease store for single-host, multi-process coordination."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        self._lock = threading.RLock()
        with self._connect() as connection:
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

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=10.0)
        connection.row_factory = sqlite3.Row
        return connection

    def acquire(
        self, plan_id: str, task_id: str, owner_id: str, lease_seconds: float,
        *, now: float | None = None,
    ) -> TaskLease | None:
        _validate_lease_request(plan_id, task_id, owner_id, lease_seconds)
        timestamp = _timestamp(now)
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM task_leases WHERE plan_id=? AND task_id=?",
                (plan_id, task_id),
            ).fetchone()
            if row is not None and float(row["expires_at"]) > timestamp:
                return None
            token = 1 if row is None else int(row["fencing_token"]) + 1
            lease = TaskLease(
                plan_id, task_id, owner_id, timestamp + lease_seconds, token
            )
            connection.execute(
                """
                INSERT INTO task_leases(plan_id, task_id, owner_id, expires_at, fencing_token)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(plan_id, task_id) DO UPDATE SET
                    owner_id=excluded.owner_id,
                    expires_at=excluded.expires_at,
                    fencing_token=excluded.fencing_token
                """,
                (plan_id, task_id, owner_id, lease.expires_at, token),
            )
            return lease

    def renew(
        self, lease: TaskLease, lease_seconds: float, *, now: float | None = None,
    ) -> TaskLease | None:
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be finite and positive")
        timestamp = _timestamp(now)
        renewed = TaskLease(
            lease.plan_id, lease.task_id, lease.owner_id,
            timestamp + lease_seconds, lease.fencing_token,
        )
        with self._lock, self._connect() as connection:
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
        with self._connect() as connection:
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
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """
                DELETE FROM task_leases
                WHERE plan_id=? AND task_id=? AND owner_id=? AND fencing_token=? AND expires_at=?
                """,
                (
                    lease.plan_id, lease.task_id, lease.owner_id,
                    lease.fencing_token, lease.expires_at,
                ),
            )
            return cursor.rowcount == 1


@dataclass(frozen=True, slots=True)
class TaskExecutionContext:
    plan_id: str
    task_id: str
    idempotency_key: str
    fencing_token: int


class TaskExecutor(Protocol):
    def execute(self, task: Task, context: TaskExecutionContext) -> str:
        """Execute one task and return a non-empty result."""


@dataclass(frozen=True, slots=True)
class TaskClaim:
    task: Task
    lease: TaskLease
    plan_version: int


@dataclass(frozen=True, slots=True)
class TaskExecutionResult:
    plan: TaskPlan
    task: Task
    succeeded: bool


class TaskExecutionEngine:
    """Claims and executes ready tasks; multiple instances may coordinate via stores."""

    def __init__(
        self, plan_store: TaskPlanStore, lease_store: TaskLeaseStore,
        executor: TaskExecutor, *, lease_seconds: float = 60.0,
        mutation_retries: int = 8,
    ) -> None:
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be finite and positive")
        if mutation_retries < 1:
            raise ValueError("mutation_retries must be at least 1")
        self.plan_store = plan_store
        self.lease_store = lease_store
        self.executor = executor
        self.lease_seconds = lease_seconds
        self.mutation_retries = mutation_retries

    def claim_next(
        self, plan_id: str, owner_id: str, *, now: float | None = None,
    ) -> TaskClaim | None:
        timestamp = _timestamp(now)
        if not owner_id or not owner_id.strip():
            raise ValueError("owner_id must be non-empty")
        plan = self._load(plan_id)
        # Pending ready tasks are preferred; expired RUNNING tasks are recoverable.
        candidates = list(plan.ready_tasks) + [
            task for task in plan.tasks if task.status == TaskStatus.RUNNING
        ]
        for candidate in candidates:
            lease = self.lease_store.acquire(
                plan_id, candidate.task_id, owner_id, self.lease_seconds,
                now=timestamp,
            )
            if lease is None:
                continue
            try:
                task_id = candidate.task_id
                current = self._load(plan_id)
                task = current._get_task(task_id)
                if task.status == TaskStatus.RUNNING:
                    current = self._mutate(
                        plan_id,
                        lambda value, selected=task_id: value.reset_running_task(selected),
                    )
                    task = current._get_task(task_id)
                if task.status != TaskStatus.PENDING or task not in current.ready_tasks:
                    self.lease_store.release(lease)
                    continue
                current = self._mutate(
                    plan_id, lambda value, selected=task_id: value.start_task(selected)
                )
                return TaskClaim(
                    current._get_task(task_id), lease, current.version
                )
            except Exception:
                self.lease_store.release(lease)
                raise
        return None

    def execute_claim(
        self, claim: TaskClaim, *, now: float | None = None,
    ) -> TaskExecutionResult:
        try:
            if not self.lease_store.is_current(claim.lease, now=now):
                raise TaskLeaseLost("task lease is no longer current")
            context = TaskExecutionContext(
                claim.lease.plan_id,
                claim.lease.task_id,
                f"{claim.lease.plan_id}:{claim.lease.task_id}",
                claim.lease.fencing_token,
            )
            try:
                result = self.executor.execute(claim.task, context)
                if not isinstance(result, str) or not result.strip():
                    raise ValueError("executor must return a non-empty string")
            except Exception as exc:
                if not self.lease_store.is_current(claim.lease, now=now):
                    raise TaskLeaseLost("task lease was lost while executing") from exc
                error_message = _error_text(exc)
                plan = self._mutate(
                    claim.lease.plan_id,
                    lambda value, error=error_message: value.fail_task(
                        claim.lease.task_id, error
                    ),
                )
                return TaskExecutionResult(
                    plan, plan._get_task(claim.lease.task_id), False
                )

            if not self.lease_store.is_current(claim.lease, now=now):
                raise TaskLeaseLost("task lease was lost while executing")
            plan = self._mutate(
                claim.lease.plan_id,
                lambda value: value.complete_task(claim.lease.task_id, result),
            )
            return TaskExecutionResult(
                plan, plan._get_task(claim.lease.task_id), True
            )
        finally:
            self.lease_store.release(claim.lease)

    def renew(self, claim: TaskClaim, *, now: float | None = None) -> TaskClaim:
        renewed = self.lease_store.renew(
            claim.lease, self.lease_seconds, now=now
        )
        if renewed is None:
            raise TaskLeaseLost("task lease could not be renewed")
        return TaskClaim(claim.task, renewed, claim.plan_version)

    def _load(self, plan_id: str) -> TaskPlan:
        plan = self.plan_store.load(plan_id)
        if plan is None:
            raise KeyError(f"unknown task plan: {plan_id}")
        return plan

    def _mutate(self, plan_id: str, operation) -> TaskPlan:
        for _ in range(self.mutation_retries):
            current = self._load(plan_id)
            changed = operation(current)
            try:
                return self.plan_store.save(changed, expected_version=current.version)
            except TaskPlanConflict:
                continue
        raise TaskPlanConflict(
            f"could not update task plan {plan_id!r} after concurrent modifications"
        )


def _validate_lease_request(
    plan_id: str, task_id: str, owner_id: str, lease_seconds: float
) -> None:
    if (
        not plan_id or not task_id or not owner_id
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


def _error_text(error: Exception) -> str:
    message = str(error).strip()
    return f"{type(error).__name__}: {message}" if message else type(error).__name__
