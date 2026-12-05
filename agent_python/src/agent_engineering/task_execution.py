"""Leased execution primitives for dependency-aware task plans.

The plan store and lease store are separate persistence contracts. A lease is
checked immediately before each plan mutation, but the two stores do not share
an atomic transaction; applications must use idempotent executors for external
side effects.
"""
from __future__ import annotations

import logging
import math
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from agent_engineering.metrics import MetricKind, MetricsRecorder, record_metric
from agent_engineering.structured_logging import log_event
from agent_engineering.task_planning import (
    Task,
    TaskPlan,
    TaskPlanConflict,
    TaskPlanStore,
    TaskStatus,
)
from agent_engineering.tracing import SpanKind, SpanStatus, TraceSpan, TraceStore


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


class TaskExecutionDeferred(RuntimeError):
    """Leave a task running for reconciliation by the next lease owner."""


class TaskExecutionEventType(StrEnum):
    EXECUTION_STARTED = "execution_started"
    EXECUTION_FINISHED = "execution_finished"


@dataclass(frozen=True, slots=True)
class TaskExecutionEvent:
    """Metadata-only lifecycle event emitted by one claimed task execution."""

    event_type: TaskExecutionEventType
    plan_id: str
    task_id: str
    worker_id: str
    fencing_token: int
    status: str | None = None
    task_status: str | None = None
    duration_ms: float | None = None
    error_type: str | None = None


TaskExecutionEventHandler = Callable[[TaskExecutionEvent], None]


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
        with self._connection() as connection:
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

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """Provide a transaction-scoped connection and always close it."""
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def acquire(
        self, plan_id: str, task_id: str, owner_id: str, lease_seconds: float,
        *, now: float | None = None,
    ) -> TaskLease | None:
        _validate_lease_request(plan_id, task_id, owner_id, lease_seconds)
        timestamp = _timestamp(now)
        with self._lock, self._connection() as connection:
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
        with self._lock, self._connection() as connection:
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
        with self._lock, self._connection() as connection:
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
    _lease_guard: Callable[[], None] | None = field(default=None, compare=False, repr=False)

    def ensure_current(self) -> None:
        if self._lease_guard is not None:
            self._lease_guard()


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


class _TaskLeaseHeartbeat:
    """Renews one lease in the background while a synchronous executor runs."""

    def __init__(
        self,
        lease_store: TaskLeaseStore,
        lease: TaskLease,
        lease_seconds: float,
        interval: float,
    ) -> None:
        self._lease_store = lease_store
        self._lease_seconds = lease_seconds
        self._interval = interval
        self._lease = lease
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._lost = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name=f"task-lease-heartbeat-{lease.task_id}",
            daemon=True,
        )

    @property
    def lease(self) -> TaskLease:
        with self._lock:
            return self._lease

    @property
    def lost(self) -> bool:
        return self._lost.is_set()

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> TaskLease:
        self._stop.set()
        self._thread.join()
        return self.lease

    def ensure_current(self) -> None:
        with self._lock:
            if self.lost or not self._lease_store.is_current(self._lease):
                raise TaskLeaseLost("task lease is no longer current")

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            with self._lock:
                try:
                    renewed = self._lease_store.renew(self._lease, self._lease_seconds)
                except Exception:
                    self._lost.set()
                    return
                if renewed is None:
                    self._lost.set()
                    return
                self._lease = renewed


class TaskExecutionEngine:
    """Claims and executes ready tasks; multiple instances may coordinate via stores."""

    def __init__(
        self, plan_store: TaskPlanStore, lease_store: TaskLeaseStore,
        executor: TaskExecutor, *, lease_seconds: float = 60.0,
        heartbeat_interval: float | None = None,
        automatic_heartbeat: bool = True,
        mutation_retries: int = 8,
        trace_store: TraceStore | None = None,
        metrics_recorder: MetricsRecorder | None = None,
        event_handler: TaskExecutionEventHandler | None = None,
    ) -> None:
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be finite and positive")
        interval = lease_seconds / 3 if heartbeat_interval is None else heartbeat_interval
        if (
            not math.isfinite(interval)
            or interval <= 0
            or interval >= lease_seconds
        ):
            raise ValueError(
                "heartbeat_interval must be finite, positive, and less than lease_seconds"
            )
        if mutation_retries < 1:
            raise ValueError("mutation_retries must be at least 1")
        if (
            callable(getattr(lease_store, "claim_task", None))
            and plan_store is not lease_store
        ):
            raise ValueError(
                "transactional task execution requires the same store instance "
                "for plan_store and lease_store"
            )
        self.plan_store = plan_store
        self.lease_store = lease_store
        self.executor = executor
        self.lease_seconds = lease_seconds
        self.heartbeat_interval = interval
        self.automatic_heartbeat = automatic_heartbeat
        self.mutation_retries = mutation_retries
        self.trace_store = trace_store
        self.metrics_recorder = metrics_recorder
        self.event_handler = event_handler

    def claim_next(
        self, plan_id: str, owner_id: str, *,
        now: float | None = None, recover_running_first: bool = False,
    ) -> TaskClaim | None:
        timestamp = _timestamp(now)
        if not owner_id or not owner_id.strip():
            raise ValueError("owner_id must be non-empty")
        plan = self._load(plan_id)
        # Pending ready tasks are preferred; expired RUNNING tasks are recoverable.
        running = [task for task in plan.tasks if task.status == TaskStatus.RUNNING]
        candidates = running if recover_running_first and running else [*plan.ready_tasks, *running]
        for candidate in candidates:
            atomic_claim = getattr(self.lease_store, "claim_task", None)
            if callable(atomic_claim):
                claimed = atomic_claim(
                    plan_id,
                    candidate.task_id,
                    owner_id,
                    self.lease_seconds,
                    now=timestamp,
                )
                if claimed is None:
                    continue
                current, lease = claimed
                return TaskClaim(
                    current._get_task(candidate.task_id), lease, current.version
                )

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
        started_at = datetime.now(UTC).isoformat()
        monotonic_started = time.perf_counter()
        status = SpanStatus.ERROR
        task_status = "unknown"
        error_type: str | None = None
        self._emit_event(TaskExecutionEventType.EXECUTION_STARTED, claim)
        try:
            result = self._execute_claim(claim, now=now)
            task_status = result.task.status.value
            status = SpanStatus.OK if result.succeeded else SpanStatus.ERROR
            return result
        except Exception as exc:
            error_type = type(exc).__name__
            raise
        finally:
            duration_ms = (time.perf_counter() - monotonic_started) * 1000
            self._emit_event(
                TaskExecutionEventType.EXECUTION_FINISHED,
                claim,
                status=status.value,
                task_status=task_status,
                duration_ms=duration_ms,
                error_type=error_type,
            )
            record_metric(
                self.metrics_recorder,
                "task.executions",
                1,
                labels={"status": status.value, "task_status": task_status},
            )
            record_metric(
                self.metrics_recorder,
                "task.execution.duration_ms",
                duration_ms,
                kind=MetricKind.OBSERVATION,
            )
            log_event(
                logging.getLogger(__name__),
                logging.INFO,
                "task.execution.finished",
                trace_id=claim.lease.plan_id,
                plan_id=claim.lease.plan_id,
                task_id=claim.lease.task_id,
                worker_id=claim.lease.owner_id,
                fencing_token=claim.lease.fencing_token,
                task_status=task_status,
                status=status.value,
                duration_ms=duration_ms,
            )
            if self.trace_store is not None:
                try:
                    self.trace_store.append(
                        TraceSpan.create(
                            trace_id=claim.lease.plan_id,
                            name="task.execute",
                            kind=SpanKind.TASK,
                            status=status,
                            started_at=started_at,
                            ended_at=datetime.now(UTC).isoformat(),
                            attributes={
                                "plan_id": claim.lease.plan_id,
                                "task_id": claim.lease.task_id,
                                "worker_id": claim.lease.owner_id,
                                "fencing_token": claim.lease.fencing_token,
                                "task_status": task_status,
                            },
                        )
                    )
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        "Task trace recording failed: error_type=%s",
                        type(exc).__name__,
                    )

    def _execute_claim(
        self, claim: TaskClaim, *, now: float | None = None,
    ) -> TaskExecutionResult:
        heartbeat: _TaskLeaseHeartbeat | None = None
        active_lease = claim.lease
        try:
            if not self.lease_store.is_current(active_lease, now=now):
                raise TaskLeaseLost("task lease is no longer current")
            # Explicit timestamps are deterministic test/manual-clock mode. In
            # normal operation, renew in a separate thread while execute() blocks.
            if now is None and self.automatic_heartbeat:
                heartbeat = _TaskLeaseHeartbeat(
                    self.lease_store,
                    active_lease,
                    self.lease_seconds,
                    self.heartbeat_interval,
                )
                heartbeat.start()

            def ensure_current() -> None:
                if heartbeat is not None:
                    heartbeat.ensure_current()
                elif not self.lease_store.is_current(active_lease, now=now):
                    raise TaskLeaseLost("task lease is no longer current")

            context = TaskExecutionContext(
                claim.lease.plan_id,
                claim.lease.task_id,
                f"{claim.lease.plan_id}:{claim.lease.task_id}",
                claim.lease.fencing_token,
                ensure_current,
            )
            execution_error: Exception | None = None
            result: str | None = None
            try:
                result = self.executor.execute(claim.task, context)
                if not isinstance(result, str) or not result.strip():
                    raise ValueError("executor must return a non-empty string")
            except (TaskExecutionDeferred, TaskLeaseLost):
                raise
            except Exception as exc:
                execution_error = exc

            if heartbeat is not None:
                active_lease = heartbeat.stop()
                if heartbeat.lost:
                    raise TaskLeaseLost(
                        "task lease was lost while executing"
                    ) from execution_error

            atomic_finalize = getattr(self.lease_store, "finalize_task", None)
            if callable(atomic_finalize):
                if execution_error is not None:
                    plan = atomic_finalize(
                        active_lease,
                        error=_error_text(execution_error),
                        now=now,
                    )
                    return TaskExecutionResult(
                        plan, plan._get_task(claim.lease.task_id), False
                    )
                assert result is not None
                plan = atomic_finalize(active_lease, result=result, now=now)
                return TaskExecutionResult(
                    plan, plan._get_task(claim.lease.task_id), True
                )

            if not self.lease_store.is_current(active_lease, now=now):
                raise TaskLeaseLost("task lease was lost while executing") from execution_error

            if execution_error is not None:
                error_message = _error_text(execution_error)
                plan = self._mutate(
                    claim.lease.plan_id,
                    lambda value, error=error_message: value.fail_task(
                        claim.lease.task_id, error
                    ),
                )
                return TaskExecutionResult(
                    plan, plan._get_task(claim.lease.task_id), False
                )

            assert result is not None
            plan = self._mutate(
                claim.lease.plan_id,
                lambda value: value.complete_task(claim.lease.task_id, result),
            )
            return TaskExecutionResult(
                plan, plan._get_task(claim.lease.task_id), True
            )
        finally:
            if heartbeat is not None and heartbeat.is_alive:
                active_lease = heartbeat.stop()
            self.lease_store.release(active_lease)

    def renew(self, claim: TaskClaim, *, now: float | None = None) -> TaskClaim:
        renewed = self.lease_store.renew(
            claim.lease, self.lease_seconds, now=now
        )
        if renewed is None:
            raise TaskLeaseLost("task lease could not be renewed")
        return TaskClaim(claim.task, renewed, claim.plan_version)

    def _emit_event(
        self,
        event_type: TaskExecutionEventType,
        claim: TaskClaim,
        *,
        status: str | None = None,
        task_status: str | None = None,
        duration_ms: float | None = None,
        error_type: str | None = None,
    ) -> None:
        if self.event_handler is None:
            return
        event = TaskExecutionEvent(
            event_type=event_type,
            plan_id=claim.lease.plan_id,
            task_id=claim.lease.task_id,
            worker_id=claim.lease.owner_id,
            fencing_token=claim.lease.fencing_token,
            status=status,
            task_status=task_status,
            duration_ms=duration_ms,
            error_type=error_type,
        )
        try:
            self.event_handler(event)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Task lifecycle event handler failed: error_type=%s",
                type(exc).__name__,
            )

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
