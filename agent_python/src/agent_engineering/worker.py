"""Worker leases and a heartbeat-backed wrapper for Agent recovery."""

from __future__ import annotations

import asyncio
import logging
import math
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from agent_engineering.agent import RunGuardRejected
from agent_engineering.checkpoint import CheckpointLeaseRejected
from agent_engineering.execution import tool_ledger_worker_lease
from agent_engineering.metrics import MetricKind, MetricsRecorder, record_metric
from agent_engineering.runtime_control import RunControl
from agent_engineering.structured_logging import log_event
from agent_engineering.tracing import SpanKind, SpanStatus, TraceSpan, TraceStore


@dataclass(frozen=True, slots=True)
class WorkerLease:
    """A time-bounded claim over one Agent run."""

    run_id: str
    owner_id: str
    expires_at: float
    fencing_token: int


class WorkerLeaseStore(Protocol):
    """Atomic lease operations shared by competing workers."""

    def acquire(
        self, run_id: str, owner_id: str, lease_seconds: float, *, now: float | None = None
    ) -> WorkerLease | None: ...

    def renew(
        self, lease: WorkerLease, lease_seconds: float, *, now: float | None = None
    ) -> WorkerLease | None: ...

    def release(self, lease: WorkerLease) -> bool: ...

    def load(self, run_id: str) -> WorkerLease | None: ...


class WorkerLeaseUnavailable(RuntimeError):
    """Raised when another worker currently owns a run lease."""


class WorkerLeaseLost(RunGuardRejected):
    """Raised when the worker can no longer prove ownership of a run."""


class InMemoryWorkerLeaseStore:
    """Thread-safe lease store for tests and single-process experiments."""

    def __init__(self) -> None:
        self._leases: dict[str, WorkerLease] = {}
        self._lock = threading.RLock()

    def acquire(
        self, run_id: str, owner_id: str, lease_seconds: float, *, now: float | None = None
    ) -> WorkerLease | None:
        _validate_request(run_id, owner_id, lease_seconds)
        timestamp = _resolve_timestamp(now)
        with self._lock:
            current = self._leases.get(run_id)
            if current is not None and current.expires_at > timestamp:
                return None
            token = current.fencing_token + 1 if current else 1
            lease = WorkerLease(run_id, owner_id, timestamp + lease_seconds, token)
            self._leases[run_id] = lease
            return lease

    def renew(
        self, lease: WorkerLease, lease_seconds: float, *, now: float | None = None
    ) -> WorkerLease | None:
        _validate_request(lease.run_id, lease.owner_id, lease_seconds)
        timestamp = _resolve_timestamp(now)
        with self._lock:
            current = self._leases.get(lease.run_id)
            if not _owns(current, lease) or current.expires_at <= timestamp:
                return None
            renewed = WorkerLease(
                lease.run_id, lease.owner_id, timestamp + lease_seconds, lease.fencing_token
            )
            self._leases[lease.run_id] = renewed
            return renewed

    def release(self, lease: WorkerLease) -> bool:
        with self._lock:
            current = self._leases.get(lease.run_id)
            if not _owns(current, lease):
                return False
            self._leases[lease.run_id] = WorkerLease(
                current.run_id, current.owner_id, 0.0, current.fencing_token
            )
            return True

    def load(self, run_id: str) -> WorkerLease | None:
        with self._lock:
            return self._leases.get(run_id)


class SQLiteWorkerLeaseStore:
    """SQLite lease store using BEGIN IMMEDIATE for atomic acquisition."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        self._lock = threading.RLock()
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS worker_leases (
                    run_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    fencing_token INTEGER NOT NULL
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
        self, run_id: str, owner_id: str, lease_seconds: float, *, now: float | None = None
    ) -> WorkerLease | None:
        _validate_request(run_id, owner_id, lease_seconds)
        timestamp = _resolve_timestamp(now)
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM worker_leases WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is not None and float(row["expires_at"]) > timestamp:
                return None
            token = int(row["fencing_token"]) + 1 if row else 1
            expires_at = timestamp + lease_seconds
            connection.execute(
                """
                INSERT INTO worker_leases(run_id, owner_id, expires_at, fencing_token)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    owner_id = excluded.owner_id,
                    expires_at = excluded.expires_at,
                    fencing_token = excluded.fencing_token
                """,
                (run_id, owner_id, expires_at, token),
            )
            return WorkerLease(run_id, owner_id, expires_at, token)

    def renew(
        self, lease: WorkerLease, lease_seconds: float, *, now: float | None = None
    ) -> WorkerLease | None:
        _validate_request(lease.run_id, lease.owner_id, lease_seconds)
        timestamp = _resolve_timestamp(now)
        expires_at = timestamp + lease_seconds
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE worker_leases SET expires_at = ?
                WHERE run_id = ? AND owner_id = ? AND fencing_token = ? AND expires_at > ?
                """,
                (
                    expires_at,
                    lease.run_id,
                    lease.owner_id,
                    lease.fencing_token,
                    timestamp,
                ),
            )
            if cursor.rowcount != 1:
                return None
            return WorkerLease(
                lease.run_id, lease.owner_id, expires_at, lease.fencing_token
            )

    def release(self, lease: WorkerLease) -> bool:
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE worker_leases SET expires_at = 0
                WHERE run_id = ? AND owner_id = ? AND fencing_token = ?
                """,
                (lease.run_id, lease.owner_id, lease.fencing_token),
            )
            return cursor.rowcount == 1

    def load(self, run_id: str) -> WorkerLease | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM worker_leases WHERE run_id = ?", (run_id,)
            ).fetchone()
        if row is None:
            return None
        return WorkerLease(
            run_id=row["run_id"],
            owner_id=row["owner_id"],
            expires_at=float(row["expires_at"]),
            fencing_token=int(row["fencing_token"]),
        )


class AgentWorker:
    """Run Agent.resume while holding and heartbeating a shared-store lease."""

    def __init__(
        self,
        agent: object,
        lease_store: WorkerLeaseStore,
        *,
        owner_id: str | None = None,
        lease_seconds: float = 30.0,
        heartbeat_interval: float | None = None,
        trace_store: TraceStore | None = None,
        metrics_recorder: MetricsRecorder | None = None,
    ) -> None:
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be finite and positive")
        interval = lease_seconds / 3 if heartbeat_interval is None else heartbeat_interval
        if not math.isfinite(interval) or interval <= 0 or interval >= lease_seconds:
            raise ValueError(
                "heartbeat_interval must be finite, positive, and less than lease_seconds"
            )
        self.agent = agent
        self.lease_store = lease_store
        self.owner_id = owner_id or str(uuid4())
        self.lease_seconds = lease_seconds
        self.heartbeat_interval = interval
        self.trace_store = trace_store
        self.metrics_recorder = metrics_recorder

    def resume(
        self, run_id: str, *, run_guard: Callable[[], None] | None = None
    ):
        """Acquire exclusive ownership, renew it in the background, and resume the run."""
        started_at = datetime.now(UTC).isoformat()
        status = SpanStatus.ERROR
        monotonic_started = time.perf_counter()
        lease = self.lease_store.acquire(
            run_id, self.owner_id, self.lease_seconds
        )
        if lease is None:
            raise WorkerLeaseUnavailable(f"run is already leased: {run_id}")

        stop = threading.Event()
        lost = threading.Event()
        lease_lock = threading.Lock()
        current_lease = [lease]

        def heartbeat() -> None:
            while not stop.wait(self.heartbeat_interval):
                with lease_lock:
                    try:
                        renewed = self.lease_store.renew(
                            current_lease[0], self.lease_seconds
                        )
                    except Exception:
                        lost.set()
                        return
                    if renewed is None:
                        lost.set()
                        return
                    current_lease[0] = renewed

        thread = threading.Thread(
            target=heartbeat, name=f"agent-lease-{run_id}", daemon=True
        )
        thread.start()

        def ensure_lease() -> None:
            if lost.is_set():
                raise WorkerLeaseLost(
                    f"worker lost lease while resuming run: {run_id}"
                )
            if run_guard is not None:
                run_guard()

        try:
            database = (
                self.lease_store.database
                if isinstance(self.lease_store, SQLiteWorkerLeaseStore) else None
            )
            with tool_ledger_worker_lease(database, lease):
                try:
                    result = self.agent.resume(run_id, run_guard=ensure_lease)
                except CheckpointLeaseRejected as exc:
                    raise WorkerLeaseLost(f"worker lease lost for run: {run_id}") from exc
            ensure_lease()
            status = SpanStatus.OK
            return result
        finally:
            stop.set()
            thread.join(timeout=max(1.0, self.heartbeat_interval * 2))
            with lease_lock:
                self.lease_store.release(current_lease[0])
            record_metric(
                self.metrics_recorder,
                "worker.resumes",
                1,
                labels={"status": status.value},
            )
            record_metric(
                self.metrics_recorder,
                "worker.resume.duration_ms",
                (time.perf_counter() - monotonic_started) * 1000,
                kind=MetricKind.OBSERVATION,
            )
            log_event(
                logging.getLogger(__name__),
                logging.INFO,
                "worker.resume.finished",
                trace_id=run_id,
                run_id=run_id,
                worker_id=self.owner_id,
                fencing_token=lease.fencing_token,
                status=status.value,
            )
            if self.trace_store is not None:
                try:
                    self.trace_store.append(
                        TraceSpan.create(
                            trace_id=run_id,
                            name="worker.resume",
                            kind=SpanKind.INTERNAL,
                            status=status,
                            started_at=started_at,
                            ended_at=datetime.now(UTC).isoformat(),
                            attributes={
                                "run_id": run_id,
                                "worker_id": self.owner_id,
                                "fencing_token": lease.fencing_token,
                            },
                        )
                    )
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        "Worker trace recording failed: error_type=%s",
                        type(exc).__name__,
                    )



class AsyncAgentWorker:
    """Resume AsyncAgent runs under a durable lease with an asyncio heartbeat.

    SQLite lease operations are individually offloaded to a thread. No database
    transaction is held across an await. The Agent must use a fenced checkpoint
    store backed by the same database as the lease store.
    """

    def __init__(
        self,
        agent: object,
        lease_store: WorkerLeaseStore,
        *,
        owner_id: str | None = None,
        lease_seconds: float = 30.0,
        heartbeat_interval: float | None = None,
        trace_store: TraceStore | None = None,
        metrics_recorder: MetricsRecorder | None = None,
    ) -> None:
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be finite and positive")
        interval = lease_seconds / 3 if heartbeat_interval is None else heartbeat_interval
        if not math.isfinite(interval) or interval <= 0 or interval >= lease_seconds:
            raise ValueError(
                "heartbeat_interval must be finite, positive, and less than lease_seconds"
            )
        if not callable(getattr(agent, "resume", None)):
            raise TypeError("agent must provide an async resume method")
        self.agent = agent
        self.lease_store = lease_store
        self.owner_id = owner_id or str(uuid4())
        self.lease_seconds = lease_seconds
        self.heartbeat_interval = interval
        self.trace_store = trace_store
        self.metrics_recorder = metrics_recorder

    async def resume(
        self,
        run_id: str,
        *,
        run_guard: Callable[[], None] | None = None,
        run_control: RunControl | None = None,
    ):
        """Acquire a lease, resume the run, and release ownership after draining."""
        started_at = datetime.now(UTC).isoformat()
        monotonic_started = time.perf_counter()
        status = SpanStatus.ERROR
        acquire_task = asyncio.create_task(
            asyncio.to_thread(
                self.lease_store.acquire, run_id, self.owner_id, self.lease_seconds
            )
        )
        try:
            lease = await asyncio.shield(acquire_task)
        except asyncio.CancelledError:
            lease = await acquire_task
            if lease is not None:
                await asyncio.to_thread(self.lease_store.release, lease)
            raise
        if lease is None:
            raise WorkerLeaseUnavailable(f"run is already leased: {run_id}")

        stop = asyncio.Event()
        lost = asyncio.Event()
        current_lease = [lease]

        async def heartbeat() -> None:
            while True:
                try:
                    await asyncio.wait_for(
                        stop.wait(), timeout=self.heartbeat_interval
                    )
                    return
                except TimeoutError:
                    pass
                try:
                    renewed = await asyncio.to_thread(
                        self.lease_store.renew,
                        current_lease[0],
                        self.lease_seconds,
                    )
                except Exception:
                    lost.set()
                    return
                if renewed is None:
                    lost.set()
                    return
                current_lease[0] = renewed

        heartbeat_task = asyncio.create_task(
            heartbeat(), name=f"async-agent-lease-{run_id}"
        )

        def ensure_lease() -> None:
            if lost.is_set():
                raise WorkerLeaseLost(
                    f"worker lost lease while resuming run: {run_id}"
                )
            if run_guard is not None:
                run_guard()

        try:
            try:
                control_options = {"run_control": run_control} if run_control is not None else {}
                database = (
                    self.lease_store.database
                    if isinstance(self.lease_store, SQLiteWorkerLeaseStore) else None
                )
                with tool_ledger_worker_lease(database, lease):
                    result = await self.agent.resume(
                        run_id,
                        run_guard=ensure_lease,
                        checkpoint_lease=lease,
                        **control_options,
                    )
            except CheckpointLeaseRejected as exc:
                raise WorkerLeaseLost(
                    f"worker lost fenced checkpoint ownership for run: {run_id}"
                ) from exc
            ensure_lease()
            status = SpanStatus.OK
            return result
        finally:
            stop.set()
            try:
                await asyncio.shield(heartbeat_task)
            finally:
                await asyncio.to_thread(
                    self.lease_store.release, current_lease[0]
                )
                record_metric(
                    self.metrics_recorder,
                    "worker.async_resumes",
                    1,
                    labels={"status": status.value},
                )
                record_metric(
                    self.metrics_recorder,
                    "worker.async_resume.duration_ms",
                    (time.perf_counter() - monotonic_started) * 1000,
                    kind=MetricKind.OBSERVATION,
                )
                log_event(
                    logging.getLogger(__name__),
                    logging.INFO,
                    "worker.async_resume.finished",
                    trace_id=run_id,
                    run_id=run_id,
                    worker_id=self.owner_id,
                    fencing_token=lease.fencing_token,
                    status=status.value,
                )
                if self.trace_store is not None:
                    try:
                        self.trace_store.append(
                            TraceSpan.create(
                                trace_id=run_id,
                                name="worker.async_resume",
                                kind=SpanKind.INTERNAL,
                                status=status,
                                started_at=started_at,
                                ended_at=datetime.now(UTC).isoformat(),
                                attributes={
                                    "run_id": run_id,
                                    "worker_id": self.owner_id,
                                    "fencing_token": lease.fencing_token,
                                },
                            )
                        )
                    except Exception as exc:
                        logging.getLogger(__name__).warning(
                            "Async worker trace recording failed: error_type=%s",
                            type(exc).__name__,
                        )

def _validate_request(run_id: str, owner_id: str, lease_seconds: float) -> None:
    if not run_id or not owner_id:
        raise ValueError("run_id and owner_id must not be empty")
    if not math.isfinite(lease_seconds) or lease_seconds <= 0:
        raise ValueError("lease_seconds must be finite and positive")


def _owns(current: WorkerLease | None, requested: WorkerLease) -> bool:
    return current is not None and (
        current.run_id,
        current.owner_id,
        current.fencing_token,
    ) == (
        requested.run_id,
        requested.owner_id,
        requested.fencing_token,
    )


def _resolve_timestamp(now: float | None) -> float:
    timestamp = time.time() if now is None else now
    if not math.isfinite(timestamp):
        raise ValueError("now must be finite")
    return timestamp
