"""Persistent task queue for submitting and dispatching Agent runs."""

from __future__ import annotations

import math
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol


class QueueTaskStatus(StrEnum):
    PENDING = "pending"
    CLAIMED = "claimed"
    COMPLETED = "completed"
    DEAD = "dead"


@dataclass(frozen=True, slots=True)
class QueueTask:
    run_id: str
    user_input: str
    status: QueueTaskStatus
    attempts: int
    max_attempts: int
    available_at: float
    created_at: float
    updated_at: float
    lease_owner: str | None = None
    lease_expires_at: float | None = None
    lease_token: int = 0
    last_error: str | None = None


@dataclass(frozen=True, slots=True)
class QueueSummary:
    """Bounded aggregate queue snapshot; never contains task payloads or identifiers."""

    pending: int
    claimed: int
    completed: int
    dead: int
    oldest_pending_age_seconds: float | None
    oldest_claimed_age_seconds: float | None
    observed_at: float

    @property
    def total(self) -> int:
        return self.pending + self.claimed + self.completed + self.dead


class RunQueueConflict(RuntimeError):
    """Raised when a run_id is submitted with a different payload."""


class QueueLeaseLost(RuntimeError):
    """Raised when a queue operation is attempted with a stale claim."""


class InterventionConflict(RuntimeError):
    """Raised when an operator command conflicts with current run state."""


class TenantQuotaExceeded(RuntimeError):
    """Raised when a tenant already has the maximum outstanding runs."""


@dataclass(frozen=True, slots=True)
class RunIntervention:
    run_id: str
    request_id: str
    kind: str
    requested_by: str
    reason: str
    requested_at: float
    decision: str | None
    decided_by: str | None
    decided_at: float | None


class RunQueue(Protocol):
    def submit(
        self, run_id: str, user_input: str, *, max_attempts: int = 3,
        now: float | None = None,
    ) -> QueueTask: ...

    def claim(
        self, owner_id: str, lease_seconds: float, *, now: float | None = None
    ) -> QueueTask | None: ...

    def renew(
        self, task: QueueTask, lease_seconds: float, *, now: float | None = None
    ) -> QueueTask | None: ...

    def complete(self, task: QueueTask, *, now: float | None = None) -> QueueTask: ...

    def retry(
        self, task: QueueTask, error: str, delay_seconds: float = 1.0,
        *, now: float | None = None,
    ) -> QueueTask: ...

    def dead_letter(
        self, task: QueueTask, error: str, *, now: float | None = None
    ) -> QueueTask: ...

    def load(self, run_id: str) -> QueueTask | None: ...

    def list_dead_letters(self, limit: int = 100) -> list[QueueTask]: ...

    def summarize(self, *, now: float | None = None) -> QueueSummary: ...


class InMemoryRunQueue:
    """Thread-safe queue implementation for tests and local experiments."""

    def __init__(self) -> None:
        self._tasks: dict[str, QueueTask] = {}
        self._lock = threading.RLock()

    def submit(
        self, run_id: str, user_input: str, *, max_attempts: int = 3,
        now: float | None = None,
    ) -> QueueTask:
        _validate_submission(run_id, user_input, max_attempts)
        timestamp = _resolve_timestamp(now)
        with self._lock:
            existing = self._tasks.get(run_id)
            if existing is not None:
                if existing.user_input != user_input:
                    raise RunQueueConflict(f"run_id already exists with another payload: {run_id}")
                return existing
            task = QueueTask(
                run_id, user_input, QueueTaskStatus.PENDING, 0, max_attempts,
                timestamp, timestamp, timestamp,
            )
            self._tasks[run_id] = task
            return task

    def claim(
        self, owner_id: str, lease_seconds: float, *, now: float | None = None
    ) -> QueueTask | None:
        _validate_claim(owner_id, lease_seconds)
        timestamp = _resolve_timestamp(now)
        with self._lock:
            candidates = sorted(
                self._tasks.values(),
                key=lambda item: (item.created_at, item.run_id),
            )
            for current in candidates:
                reclaimable = (
                    current.status == QueueTaskStatus.PENDING
                    and current.available_at <= timestamp
                ) or (
                    current.status == QueueTaskStatus.CLAIMED
                    and (current.lease_expires_at or 0) <= timestamp
                )
                if not reclaimable:
                    continue
                if current.attempts >= current.max_attempts:
                    self._tasks[current.run_id] = _dead(
                        current, "maximum claim attempts exceeded", timestamp
                    )
                    continue
                claimed = QueueTask(
                    **{
                        **_as_dict(current),
                        "status": QueueTaskStatus.CLAIMED,
                        "attempts": current.attempts + 1,
                        "updated_at": timestamp,
                        "lease_owner": owner_id,
                        "lease_expires_at": timestamp + lease_seconds,
                        "lease_token": current.lease_token + 1,
                    }
                )
                self._tasks[current.run_id] = claimed
                return claimed
            return None

    def renew(
        self, task: QueueTask, lease_seconds: float, *, now: float | None = None
    ) -> QueueTask | None:
        _validate_claim(task.lease_owner or "", lease_seconds)
        timestamp = _resolve_timestamp(now)
        with self._lock:
            current = self._tasks.get(task.run_id)
            if current is None or current.status != QueueTaskStatus.CLAIMED:
                return None
            if (
                current.lease_owner != task.lease_owner
                or current.lease_token != task.lease_token
                or (current.lease_expires_at or 0) <= timestamp
            ):
                return None
            renewed = QueueTask(
                **{
                    **_as_dict(current),
                    "lease_expires_at": timestamp + lease_seconds,
                    "updated_at": timestamp,
                }
            )
            self._tasks[task.run_id] = renewed
            return renewed

    def complete(self, task: QueueTask, *, now: float | None = None) -> QueueTask:
        timestamp = _resolve_timestamp(now)
        with self._lock:
            current = _require_claim(self._tasks.get(task.run_id), task, timestamp)
            completed = QueueTask(
                **{
                    **_as_dict(current),
                    "status": QueueTaskStatus.COMPLETED,
                    "updated_at": timestamp,
                    "lease_owner": None,
                    "lease_expires_at": None,
                }
            )
            self._tasks[task.run_id] = completed
            return completed

    def retry(
        self, task: QueueTask, error: str, delay_seconds: float = 1.0,
        *, now: float | None = None,
    ) -> QueueTask:
        if not math.isfinite(delay_seconds) or delay_seconds < 0:
            raise ValueError("delay_seconds must be finite and not negative")
        timestamp = _resolve_timestamp(now)
        with self._lock:
            current = _require_claim(self._tasks.get(task.run_id), task, timestamp)
            if current.attempts >= current.max_attempts:
                updated = _dead(current, error, timestamp)
            else:
                updated = QueueTask(
                    **{
                        **_as_dict(current),
                        "status": QueueTaskStatus.PENDING,
                        "available_at": timestamp + delay_seconds,
                        "updated_at": timestamp,
                        "lease_owner": None,
                        "lease_expires_at": None,
                        "last_error": error,
                    }
                )
            self._tasks[task.run_id] = updated
            return updated

    def dead_letter(
        self, task: QueueTask, error: str, *, now: float | None = None
    ) -> QueueTask:
        timestamp = _resolve_timestamp(now)
        with self._lock:
            current = _require_claim(self._tasks.get(task.run_id), task, timestamp)
            updated = _dead(current, error, timestamp)
            self._tasks[task.run_id] = updated
            return updated

    def load(self, run_id: str) -> QueueTask | None:
        with self._lock:
            return self._tasks.get(run_id)

    def summarize(self, *, now: float | None = None) -> QueueSummary:
        timestamp = _resolve_timestamp(now)
        with self._lock:
            tasks = tuple(self._tasks.values())
        grouped = {
            status: [task for task in tasks if task.status == status]
            for status in QueueTaskStatus
        }
        pending_created = min(
            (task.created_at for task in grouped[QueueTaskStatus.PENDING]), default=None
        )
        claimed_created = min(
            (task.created_at for task in grouped[QueueTaskStatus.CLAIMED]), default=None
        )
        return QueueSummary(
            pending=len(grouped[QueueTaskStatus.PENDING]),
            claimed=len(grouped[QueueTaskStatus.CLAIMED]),
            completed=len(grouped[QueueTaskStatus.COMPLETED]),
            dead=len(grouped[QueueTaskStatus.DEAD]),
            oldest_pending_age_seconds=(
                max(0.0, timestamp - pending_created)
                if pending_created is not None else None
            ),
            oldest_claimed_age_seconds=(
                max(0.0, timestamp - claimed_created)
                if claimed_created is not None else None
            ),
            observed_at=timestamp,
        )

    def list_dead_letters(self, limit: int = 100) -> list[QueueTask]:
        if limit < 1:
            raise ValueError("limit must be positive")
        with self._lock:
            items = [
                task for task in self._tasks.values()
                if task.status == QueueTaskStatus.DEAD
            ]
            return sorted(items, key=lambda item: item.updated_at)[:limit]


class SQLiteRunQueue:
    """SQLite-backed queue with atomic claims and expiring visibility leases."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        self._lock = threading.RLock()
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_run_queue_tenants (
                    run_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    submitted_by TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_agent_run_queue_tenants_id
                ON agent_run_queue_tenants(tenant_id)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_run_interventions (
                    run_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    requested_by TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    requested_at REAL NOT NULL,
                    decision TEXT,
                    decided_by TEXT,
                    decided_at REAL,
                    PRIMARY KEY (run_id, request_id)
                )
                """
            )
            connection.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_run_interventions_active
                ON agent_run_interventions(run_id) WHERE decision IS NULL
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_run_queue (
                    run_id TEXT PRIMARY KEY,
                    user_input TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL,
                    max_attempts INTEGER NOT NULL,
                    available_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    lease_owner TEXT,
                    lease_expires_at REAL,
                    lease_token INTEGER NOT NULL,
                    last_error TEXT
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_run_queue_stats (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    pending INTEGER NOT NULL,
                    claimed INTEGER NOT NULL,
                    completed INTEGER NOT NULL,
                    dead INTEGER NOT NULL
                )
                """
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO agent_run_queue_stats(
                    singleton, pending, claimed, completed, dead
                )
                SELECT 1,
                    COALESCE(SUM(status = 'pending'), 0),
                    COALESCE(SUM(status = 'claimed'), 0),
                    COALESCE(SUM(status = 'completed'), 0),
                    COALESCE(SUM(status = 'dead'), 0)
                FROM agent_run_queue
                """
            )
            connection.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_agent_run_queue_stats_insert
                AFTER INSERT ON agent_run_queue
                BEGIN
                    UPDATE agent_run_queue_stats
                    SET pending = pending + (NEW.status = 'pending'),
                        claimed = claimed + (NEW.status = 'claimed'),
                        completed = completed + (NEW.status = 'completed'),
                        dead = dead + (NEW.status = 'dead')
                    WHERE singleton = 1;
                END
                """
            )
            connection.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_agent_run_queue_stats_status
                AFTER UPDATE OF status ON agent_run_queue
                WHEN OLD.status != NEW.status
                BEGIN
                    UPDATE agent_run_queue_stats
                    SET pending = pending - (OLD.status = 'pending')
                                  + (NEW.status = 'pending'),
                        claimed = claimed - (OLD.status = 'claimed')
                                  + (NEW.status = 'claimed'),
                        completed = completed - (OLD.status = 'completed')
                                    + (NEW.status = 'completed'),
                        dead = dead - (OLD.status = 'dead') + (NEW.status = 'dead')
                    WHERE singleton = 1;
                END
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_agent_run_queue_status_created
                ON agent_run_queue(status, created_at)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_agent_run_queue_ready
                ON agent_run_queue(status, available_at, created_at)
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=10.0)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """Provide a transaction-scoped connection and always close it."""
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def submit(
        self, run_id: str, user_input: str, *, max_attempts: int = 3,
        now: float | None = None,
        tenant_id: str | None = None,
        submitted_by: str | None = None,
        max_outstanding: int | None = None,
        require_owner: bool = False,
        reserved_run_id: str | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> QueueTask:
        """Submit, optionally inside a caller-owned immediate write transaction."""
        _validate_submission(run_id, user_input, max_attempts)
        scoped = (tenant_id, submitted_by, max_outstanding)
        if any(value is not None for value in scoped) and (
            not isinstance(tenant_id, str) or not tenant_id.strip()
            or not isinstance(submitted_by, str) or not submitted_by.strip()
            or (max_outstanding is None and not require_owner)
            or (max_outstanding is not None and (
                type(max_outstanding) is not int or max_outstanding < 1
            ))
        ):
            raise ValueError("tenant submissions require a tenant, actor, and positive limit")
        if require_owner and tenant_id is None:
            raise ValueError("owned submissions require a tenant and actor")
        timestamp = _resolve_timestamp(now)
        if connection is not None and not connection.in_transaction:
            raise ValueError("submission requires an active transaction")
        with (
            self._lock if connection is None else nullcontext(),
            self._connection() if connection is None else nullcontext(connection) as db,
        ):
            if connection is None:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """
                SELECT q.*, t.tenant_id, t.submitted_by FROM agent_run_queue q
                LEFT JOIN agent_run_queue_tenants t ON t.run_id = q.run_id
                WHERE q.run_id = ?
                """,
                (run_id,),
            ).fetchone()
            if row is not None:
                if require_owner and (
                    row["tenant_id"] != tenant_id or row["submitted_by"] != submitted_by
                ):
                    raise KeyError(run_id)
                existing = _from_row(row)
                if row["tenant_id"] != tenant_id or existing.user_input != user_input:
                    raise RunQueueConflict(f"run_id already exists with another payload: {run_id}")
                return existing
            if reserved_run_id is not None and db.execute(
                "SELECT 1 FROM agent_run_queue WHERE run_id = ?", (reserved_run_id,),
            ).fetchone() is not None:
                raise KeyError(run_id)
            if max_outstanding is not None:
                count = db.execute(
                    """
                    SELECT COUNT(*) FROM agent_run_queue_tenants t
                    JOIN agent_run_queue q ON q.run_id = t.run_id
                    WHERE t.tenant_id = ? AND q.status IN ('pending', 'claimed')
                    """,
                    (tenant_id,),
                ).fetchone()[0]
                if count >= max_outstanding:
                    raise TenantQuotaExceeded("tenant outstanding-run quota reached")
            if tenant_id is not None:
                db.execute(
                    "INSERT INTO agent_run_queue_tenants VALUES (?, ?, ?)",
                    (run_id, tenant_id, submitted_by),
                )
            db.execute(
                """
                INSERT INTO agent_run_queue(
                    run_id, user_input, status, attempts, max_attempts,
                    available_at, created_at, updated_at, lease_owner,
                    lease_expires_at, lease_token, last_error
                ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, NULL, NULL, 0, NULL)
                """,
                (
                    run_id, user_input, QueueTaskStatus.PENDING.value,
                    max_attempts, timestamp, timestamp, timestamp,
                ),
            )
            row = db.execute(
                "SELECT * FROM agent_run_queue WHERE run_id = ?", (run_id,)
            ).fetchone()
            return _from_row(row)

    def claim(
        self, owner_id: str, lease_seconds: float, *, now: float | None = None
    ) -> QueueTask | None:
        _validate_claim(owner_id, lease_seconds)
        timestamp = _resolve_timestamp(now)
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            expired_cancellations = connection.execute(
                """
                SELECT q.run_id FROM agent_run_queue q
                JOIN agent_run_interventions i ON i.run_id = q.run_id
                WHERE q.status = 'claimed' AND q.lease_expires_at <= ?
                    AND i.kind = 'cancel' AND i.decision IS NULL
                """,
                (timestamp,),
            ).fetchall()
            for cancellation in expired_cancellations:
                self._finalize_cancellation(connection, cancellation["run_id"], timestamp)
            connection.execute(
                """
                UPDATE agent_run_queue
                SET status = ?, last_error = COALESCE(last_error, ?),
                    updated_at = ?, lease_owner = NULL, lease_expires_at = NULL
                WHERE attempts >= max_attempts AND NOT EXISTS (
                    SELECT 1 FROM agent_run_interventions AS intervention
                    WHERE intervention.run_id = agent_run_queue.run_id AND decision IS NULL
                ) AND (
                    (status = ? AND available_at <= ?)
                    OR (status = ? AND lease_expires_at <= ?)
                )
                """,
                (
                    QueueTaskStatus.DEAD.value, "maximum claim attempts exceeded",
                    timestamp, QueueTaskStatus.PENDING.value, timestamp,
                    QueueTaskStatus.CLAIMED.value, timestamp,
                ),
            )
            row = connection.execute(
                """
                SELECT * FROM agent_run_queue
                WHERE attempts < max_attempts AND NOT EXISTS (
                    SELECT 1 FROM agent_run_interventions AS intervention
                    WHERE intervention.run_id = agent_run_queue.run_id AND decision IS NULL
                ) AND (
                    (status = ? AND available_at <= ?)
                    OR (status = ? AND lease_expires_at <= ?)
                )
                ORDER BY created_at, run_id
                LIMIT 1
                """,
                (
                    QueueTaskStatus.PENDING.value, timestamp,
                    QueueTaskStatus.CLAIMED.value, timestamp,
                ),
            ).fetchone()
            if row is None:
                return None
            token = int(row["lease_token"]) + 1
            expires_at = timestamp + lease_seconds
            connection.execute(
                """
                UPDATE agent_run_queue
                SET status = ?, attempts = attempts + 1, updated_at = ?,
                    lease_owner = ?, lease_expires_at = ?, lease_token = ?
                WHERE run_id = ?
                """,
                (
                    QueueTaskStatus.CLAIMED.value, timestamp, owner_id,
                    expires_at, token, row["run_id"],
                ),
            )
            claimed = connection.execute(
                "SELECT * FROM agent_run_queue WHERE run_id = ?", (row["run_id"],)
            ).fetchone()
            return _from_row(claimed)

    def request_pause(
        self, run_id: str, request_id: str, *, actor: str, reason: str
    ) -> RunIntervention:
        """Hold a queued run until an operator approves or rejects this request."""
        return self._request_intervention(run_id, request_id, actor, reason, kind="pause")

    def request_recovery(
        self, run_id: str, request_id: str, *, actor: str, reason: str
    ) -> RunIntervention:
        """Request an approved redrive of a dead-lettered queue entry."""
        return self._request_intervention(run_id, request_id, actor, reason, kind="recovery")

    def request_cancellation(self, run_id: str, *, actor: str) -> RunIntervention:
        """Cancel a pending run or stop a claimed run at its execution boundary."""
        return self._request_intervention(
            run_id, "host-cancellation", actor, "Cancellation requested", kind="cancel"
        )

    def _request_intervention(
        self, run_id: str, request_id: str, actor: str, reason: str, *, kind: str
    ) -> RunIntervention:
        _validate_intervention_input(run_id, request_id, actor, reason)
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self._write_intervention(connection, run_id, request_id, actor, reason, kind)

    def cancel_owned_host_run(
        self, connection: sqlite3.Connection, run_id: str, actor: str,
    ) -> None:
        """Cancel within an already authorized host write transaction."""
        self._write_intervention(
            connection, run_id, "host-cancellation", actor, "Cancellation requested", "cancel",
        )

    def _write_intervention(
        self, connection: sqlite3.Connection, run_id: str, request_id: str,
        actor: str, reason: str, kind: str,
    ) -> RunIntervention:
        existing = self._intervention(connection, run_id, request_id)
        if existing is not None:
            if (existing.requested_by, existing.reason, existing.kind) != (actor, reason, kind):
                raise InterventionConflict("request ID already used with different data")
            return existing
        task = connection.execute(
            "SELECT status, lease_expires_at, last_error FROM agent_run_queue WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if task is None:
            raise KeyError(run_id)
        allowed = (
            (QueueTaskStatus.DEAD,) if kind == "recovery"
            else (QueueTaskStatus.PENDING, QueueTaskStatus.CLAIMED)
        )
        if task["status"] not in allowed:
            raise InterventionConflict(f"run state does not support intervention kind: {kind}")
        if kind == "recovery" and task["last_error"] == "RunCancelledError":
            raise InterventionConflict("cancelled runs cannot be redriven")
        if self._intervention(connection, run_id) is not None:
            raise InterventionConflict("run already has an active pause request")
        timestamp = time.time()
        connection.execute(
            """
            INSERT INTO agent_run_interventions(
                run_id, request_id, kind, requested_by, reason, requested_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (run_id, request_id, kind, actor, reason, timestamp),
        )
        if kind == "cancel" and (
            task["status"] == QueueTaskStatus.PENDING or task["lease_expires_at"] <= timestamp
        ):
            self._finalize_cancellation(connection, run_id, timestamp)
        return self._require_intervention(connection, run_id, request_id)

    def active_intervention(
        self, run_id: str, *, connection: sqlite3.Connection | None = None,
    ) -> RunIntervention | None:
        if connection is not None:
            return self._intervention(connection, run_id)
        with self._connection() as connection:
            return self._intervention(connection, run_id)

    def intervention_history(self, run_id: str) -> tuple[RunIntervention, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_run_interventions WHERE run_id = ? ORDER BY rowid",
                (run_id,),
            )
            return tuple(RunIntervention(**dict(row)) for row in rows)

    def park(self, task: QueueTask) -> QueueTask:
        """Release a live claim at an intervention boundary without spending a retry."""
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = time.time()
            self._assert_claim(connection, task, now)
            intervention = self._intervention(connection, task.run_id)
            if intervention is None:
                raise InterventionConflict("cannot park a run without an active pause")
            if intervention.kind == "cancel":
                return self._finalize_cancellation(connection, task.run_id, now)
            return self._requeue_intervention(connection, task.run_id, now, refund=True)

    def decide_intervention(
        self, run_id: str, request_id: str, *, actor: str, approved: bool
    ) -> RunIntervention:
        """Approve a drained run for dispatch, or reject it into the dead-letter queue."""
        _validate_intervention_input(run_id, request_id, actor)
        if type(approved) is not bool:
            raise TypeError("approved must be a bool")
        decision = "approved" if approved else "rejected"
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            intervention = self._require_intervention(connection, run_id, request_id)
            if intervention.kind == "cancel":
                raise InterventionConflict("cancellation requests do not require approval")
            if intervention.decision is not None:
                if (intervention.decision, intervention.decided_by) != (decision, actor):
                    raise InterventionConflict("pause request already has a different decision")
                return intervention
            now = time.time()
            row = connection.execute(
                "SELECT * FROM agent_run_queue WHERE run_id = ?", (run_id,)
            ).fetchone()
            task = _from_row(row)
            claimed = task.status == QueueTaskStatus.CLAIMED
            if claimed and (task.lease_expires_at or 0) > now:
                raise InterventionConflict("worker still holds a live lease for this run")
            if intervention.kind == "recovery":
                if task.status != QueueTaskStatus.DEAD:
                    raise InterventionConflict("recovery requires a dead-lettered run")
                if approved:
                    connection.execute(
                        """
                        UPDATE agent_run_queue
                        SET status = 'pending', attempts = 0, available_at = ?, updated_at = ?,
                            last_error = NULL
                        WHERE run_id = ?
                        """,
                        (now, now, run_id),
                    )
            elif task.status not in (QueueTaskStatus.PENDING, QueueTaskStatus.CLAIMED):
                raise InterventionConflict("run is already terminal")
            elif approved:
                self._requeue_intervention(connection, run_id, now, refund=claimed)
            else:
                connection.execute(
                    """
                    UPDATE agent_run_queue SET status = 'dead', updated_at = ?,
                        lease_owner = NULL, lease_expires_at = NULL, last_error = ?
                    WHERE run_id = ?
                    """,
                    (now, "operator rejected intervention", run_id),
                )
            connection.execute(
                """
                UPDATE agent_run_interventions
                SET decision = ?, decided_by = ?, decided_at = ?
                WHERE run_id = ? AND request_id = ?
                """,
                (decision, actor, now, run_id, request_id),
            )
            return self._require_intervention(connection, run_id, request_id)

    @staticmethod
    def _intervention(
        connection: sqlite3.Connection, run_id: str, request_id: str | None = None
    ) -> RunIntervention | None:
        if request_id is None:
            row = connection.execute(
                "SELECT * FROM agent_run_interventions WHERE run_id = ? AND decision IS NULL",
                (run_id,),
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT * FROM agent_run_interventions WHERE run_id = ? AND request_id = ?",
                (run_id, request_id),
            ).fetchone()
        return RunIntervention(**dict(row)) if row is not None else None

    def _require_intervention(
        self, connection: sqlite3.Connection, run_id: str, request_id: str
    ) -> RunIntervention:
        intervention = self._intervention(connection, run_id, request_id)
        if intervention is None:
            raise KeyError((run_id, request_id))
        return intervention

    @staticmethod
    def _finalize_cancellation(
        connection: sqlite3.Connection, run_id: str, now: float
    ) -> QueueTask:
        row = connection.execute(
            """
            UPDATE agent_run_queue
            SET status = 'dead', updated_at = ?, lease_owner = NULL, lease_expires_at = NULL,
                last_error = 'RunCancelledError'
            WHERE run_id = ? RETURNING *
            """,
            (now, run_id),
        ).fetchone()
        connection.execute(
            """
            UPDATE agent_run_interventions SET decision = 'cancelled', decided_at = ?
            WHERE run_id = ? AND kind = 'cancel' AND decision IS NULL
            """,
            (now, run_id),
        )
        return _from_row(row)

    @staticmethod
    def _requeue_intervention(
        connection: sqlite3.Connection, run_id: str, now: float, *, refund: bool
    ) -> QueueTask:
        row = connection.execute(
            """
            UPDATE agent_run_queue
            SET status = 'pending', attempts = attempts - ?, available_at = ?, updated_at = ?,
                lease_owner = NULL, lease_expires_at = NULL
            WHERE run_id = ? RETURNING *
            """,
            (int(refund), now, now, run_id),
        ).fetchone()
        return _from_row(row)

    def renew(
        self, task: QueueTask, lease_seconds: float, *, now: float | None = None
    ) -> QueueTask | None:
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be finite and positive")
        timestamp = _resolve_timestamp(now)
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE agent_run_queue SET lease_expires_at = ?, updated_at = ?
                WHERE run_id = ? AND status = ? AND lease_owner = ?
                    AND lease_token = ? AND lease_expires_at > ?
                """,
                (
                    timestamp + lease_seconds, timestamp, task.run_id,
                    QueueTaskStatus.CLAIMED.value, task.lease_owner,
                    task.lease_token, timestamp,
                ),
            )
            if cursor.rowcount != 1:
                return None
            row = connection.execute(
                "SELECT * FROM agent_run_queue WHERE run_id = ?", (task.run_id,)
            ).fetchone()
            return _from_row(row)

    def complete(self, task: QueueTask, *, now: float | None = None) -> QueueTask:
        timestamp = _resolve_timestamp(now)
        return self._finish_claim(
            task, QueueTaskStatus.COMPLETED, None, timestamp, None
        )

    def retry(
        self, task: QueueTask, error: str, delay_seconds: float = 1.0,
        *, now: float | None = None, honor_cancellation: bool = False,
        refund_attempt: bool = False,
    ) -> QueueTask:
        if not math.isfinite(delay_seconds) or delay_seconds < 0:
            raise ValueError("delay_seconds must be finite and not negative")
        timestamp = _resolve_timestamp(now)
        if task.attempts >= task.max_attempts and not refund_attempt:
            return self._finish_claim(
                task, QueueTaskStatus.DEAD, error, timestamp, error,
                honor_cancellation=honor_cancellation,
            )
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._assert_claim(connection, task, timestamp)
            if honor_cancellation:
                intervention = self._intervention(connection, task.run_id)
                if intervention is not None and intervention.kind == "cancel":
                    return self._finalize_cancellation(connection, task.run_id, timestamp)
            connection.execute(
                """
                UPDATE agent_run_queue
                SET status = ?, available_at = ?, updated_at = ?,
                    lease_owner = NULL, lease_expires_at = NULL, last_error = ?,
                    attempts = attempts - ?
                WHERE run_id = ?
                """,
                (
                    QueueTaskStatus.PENDING.value, timestamp + delay_seconds,
                    timestamp, error, int(refund_attempt), task.run_id,
                ),
            )
            row = connection.execute(
                "SELECT * FROM agent_run_queue WHERE run_id = ?", (task.run_id,)
            ).fetchone()
            return _from_row(row)

    def dead_letter(
        self, task: QueueTask, error: str, *, now: float | None = None
    ) -> QueueTask:
        timestamp = _resolve_timestamp(now)
        return self._finish_claim(
            task, QueueTaskStatus.DEAD, error, timestamp, error
        )

    def _finish_claim(
        self, task: QueueTask, status: QueueTaskStatus, error: str | None,
        timestamp: float, last_error: str | None, *, honor_cancellation: bool = False,
    ) -> QueueTask:
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._assert_claim(connection, task, timestamp)
            if honor_cancellation:
                intervention = self._intervention(connection, task.run_id)
                if intervention is not None and intervention.kind == "cancel":
                    return self._finalize_cancellation(connection, task.run_id, timestamp)
            connection.execute(
                """
                UPDATE agent_run_interventions
                SET decision = 'superseded', decided_at = ?
                WHERE run_id = ? AND decision IS NULL
                """,
                (timestamp, task.run_id),
            )
            connection.execute(
                """
                UPDATE agent_run_queue
                SET status = ?, updated_at = ?, lease_owner = NULL,
                    lease_expires_at = NULL, last_error = ?
                WHERE run_id = ?
                """,
                (status.value, timestamp, last_error, task.run_id),
            )
            return _from_row(
                connection.execute(
                    "SELECT * FROM agent_run_queue WHERE run_id = ?", (task.run_id,)
                ).fetchone()
            )

    def _assert_claim(
        self, connection: sqlite3.Connection, task: QueueTask, now: float
    ) -> None:
        row = connection.execute(
            "SELECT * FROM agent_run_queue WHERE run_id = ?", (task.run_id,)
        ).fetchone()
        if row is None or (
            row["status"] != QueueTaskStatus.CLAIMED.value
            or row["lease_owner"] != task.lease_owner
            or int(row["lease_token"]) != task.lease_token
            or float(row["lease_expires_at"] or 0) <= now
        ):
            raise QueueLeaseLost(f"queue claim lost for run: {task.run_id}")

    def load(
        self, run_id: str, *, connection: sqlite3.Connection | None = None,
    ) -> QueueTask | None:
        if connection is None:
            with self._connection() as connection:
                return self.load(run_id, connection=connection)
        row = connection.execute(
            "SELECT * FROM agent_run_queue WHERE run_id = ?", (run_id,),
        ).fetchone()
        return _from_row(row) if row else None

    @contextmanager
    def owned_host_run(
        self, run_id: str, tenant_id: str, actor: str, *, write: bool = False,
    ) -> Iterator[tuple[sqlite3.Connection, QueueTask]]:
        """Use one SQLite snapshot for ownership, run state and host operations."""
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            row = connection.execute(
                """
                SELECT q.* FROM agent_run_queue q
                JOIN agent_run_queue_tenants t ON t.run_id = q.run_id
                WHERE q.run_id = ? AND t.tenant_id = ? AND t.submitted_by = ?
                """,
                (run_id, tenant_id, actor),
            ).fetchone()
            if row is None:
                raise KeyError(run_id)
            yield connection, _from_row(row)

    def recent(self, limit: int) -> list[QueueTask]:
        """Read a bounded page of recent runs without claiming or updating them."""
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_run_queue ORDER BY created_at DESC, run_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_from_row(row) for row in rows]

    def summarize(self, *, now: float | None = None) -> QueueSummary:
        timestamp = _resolve_timestamp(now)
        # Counts are maintained transactionally by SQLite triggers; oldest ages
        # use indexed MIN lookups and never hydrate task payload rows.
        with self._connection() as connection:
            connection.execute("BEGIN")
            counts_row = connection.execute(
                """
                SELECT pending, claimed, completed, dead
                FROM agent_run_queue_stats WHERE singleton = 1
                """
            ).fetchone()
            pending_row = connection.execute(
                "SELECT MIN(created_at) AS oldest FROM agent_run_queue "
                "WHERE status = ?",
                (QueueTaskStatus.PENDING.value,),
            ).fetchone()
            claimed_row = connection.execute(
                "SELECT MIN(created_at) AS oldest FROM agent_run_queue "
                "WHERE status = ?",
                (QueueTaskStatus.CLAIMED.value,),
            ).fetchone()
        if counts_row is None:
            raise RuntimeError("queue aggregate state is not initialized")
        pending_created = (
            float(pending_row["oldest"]) if pending_row["oldest"] is not None else None
        )
        claimed_created = (
            float(claimed_row["oldest"]) if claimed_row["oldest"] is not None else None
        )
        return QueueSummary(
            pending=int(counts_row["pending"]),
            claimed=int(counts_row["claimed"]),
            completed=int(counts_row["completed"]),
            dead=int(counts_row["dead"]),
            oldest_pending_age_seconds=(
                max(0.0, timestamp - pending_created)
                if pending_created is not None else None
            ),
            oldest_claimed_age_seconds=(
                max(0.0, timestamp - claimed_created)
                if claimed_created is not None else None
            ),
            observed_at=timestamp,
        )

    def list_dead_letters(self, limit: int = 100) -> list[QueueTask]:
        if limit < 1:
            raise ValueError("limit must be positive")
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM agent_run_queue WHERE status = ?
                ORDER BY updated_at LIMIT ?
                """,
                (QueueTaskStatus.DEAD.value, limit),
            ).fetchall()
        return [_from_row(row) for row in rows]


def _validate_intervention_input(*values: str) -> None:
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError("intervention identifiers, actor, and reason must be non-empty strings")


def _validate_submission(run_id: str, user_input: str, max_attempts: int) -> None:
    if not run_id or not user_input.strip():
        raise ValueError("run_id and non-empty user_input are required")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")


def _validate_claim(owner_id: str, lease_seconds: float) -> None:
    if not owner_id or not math.isfinite(lease_seconds) or lease_seconds <= 0:
        raise ValueError("owner_id and finite positive lease_seconds are required")


def _require_claim(
    current: QueueTask | None, requested: QueueTask, now: float
) -> QueueTask:
    if current is None or (
        current.status != QueueTaskStatus.CLAIMED
        or current.lease_owner != requested.lease_owner
        or current.lease_token != requested.lease_token
        or (current.lease_expires_at or 0) <= now
    ):
        raise QueueLeaseLost(f"queue claim lost for run: {requested.run_id}")
    return current


def _dead(task: QueueTask, error: str, timestamp: float) -> QueueTask:
    return QueueTask(
        **{
            **_as_dict(task),
            "status": QueueTaskStatus.DEAD,
            "updated_at": timestamp,
            "lease_owner": None,
            "lease_expires_at": None,
            "last_error": error,
        }
    )


def _as_dict(task: QueueTask) -> dict[str, object]:
    return {
        field: getattr(task, field)
        for field in QueueTask.__dataclass_fields__
    }


def _from_row(row: sqlite3.Row) -> QueueTask:
    return QueueTask(
        run_id=row["run_id"],
        user_input=row["user_input"],
        status=QueueTaskStatus(row["status"]),
        attempts=int(row["attempts"]),
        max_attempts=int(row["max_attempts"]),
        available_at=float(row["available_at"]),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
        lease_owner=row["lease_owner"],
        lease_expires_at=(
            float(row["lease_expires_at"])
            if row["lease_expires_at"] is not None else None
        ),
        lease_token=int(row["lease_token"]),
        last_error=row["last_error"],
    )


def _resolve_timestamp(now: float | None) -> float:
    timestamp = time.time() if now is None else now
    if not math.isfinite(timestamp):
        raise ValueError("now must be finite")
    return timestamp
