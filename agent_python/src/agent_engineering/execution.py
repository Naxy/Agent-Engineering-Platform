"""Durable tool-execution ledger for safe Agent recovery.

The ledger prevents automatic re-execution after an execution has started but its
outcome is not durably known. It does not make external side effects transactional:
tools must still honor the supplied idempotency key or expose reconciliation.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Protocol

from agent_engineering.checkpoint import CheckpointLeaseRejected

if TYPE_CHECKING:
    from agent_engineering.worker import WorkerLease

_worker_lease: ContextVar[tuple[Path, WorkerLease] | None] = ContextVar(
    "tool_ledger_worker_lease", default=None
)


@contextmanager
def tool_ledger_worker_lease(database: str | None, lease: WorkerLease):
    """Bind the current execution to its SQLite lease without changing custom agents."""
    if database is None:
        yield
        return
    scope = (Path(database).resolve(), lease)
    active = _worker_lease.get()
    if active is not None and active != scope:
        raise CheckpointLeaseRejected("conflicting SQLite worker lease context")
    token = _worker_lease.set(scope)
    try:
        yield
    finally:
        _worker_lease.reset(token)


def require_fenced_tool_ledger(ledger: ExecutionLedger) -> None:
    if _worker_lease.get() is not None and not isinstance(ledger, SQLiteExecutionLedger):
        raise CheckpointLeaseRejected("SQLite workers require a fenced SQLite tool ledger")


def default_execution_ledger(checkpoint_store: object) -> ExecutionLedger:
    from agent_engineering.checkpoint import SQLiteCheckpointStore, SQLiteFencedCheckpointStore

    if isinstance(checkpoint_store, (SQLiteCheckpointStore, SQLiteFencedCheckpointStore)):
        return SQLiteExecutionLedger(checkpoint_store.database)
    return InMemoryExecutionLedger()


class ToolExecutionStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ToolExecutionContext:
    run_id: str
    tool_call_id: str
    idempotency_key: str

    @classmethod
    def create(cls, run_id: str, tool_call_id: str) -> ToolExecutionContext:
        if not run_id or not tool_call_id:
            raise ValueError("run_id and tool_call_id must not be empty")
        raw = json.dumps(
            [run_id, tool_call_id], ensure_ascii=False, separators=(",", ":")
        ).encode()
        key = hashlib.sha256(raw).hexdigest()
        return cls(run_id=run_id, tool_call_id=tool_call_id, idempotency_key=key)


@dataclass(frozen=True, slots=True)
class ToolExecutionRecord:
    run_id: str
    tool_call_id: str
    idempotency_key: str
    tool_name: str
    status: ToolExecutionStatus
    result_content: str | None = None
    error: str | None = None


class ToolOutcomeUnknown(RuntimeError):
    """Raised when a previous process may have executed a tool but did not commit its result."""


class ToolExecutionPreviouslyFailed(RuntimeError):
    """Raised when a tool call previously failed and is not safe to retry automatically."""


class ExecutionLedger(Protocol):
    def start(self, record: ToolExecutionRecord) -> tuple[ToolExecutionRecord, bool]: ...
    def succeed(self, idempotency_key: str, result_content: str) -> ToolExecutionRecord: ...
    def fail(self, idempotency_key: str, error: str) -> ToolExecutionRecord: ...
    def load(self, idempotency_key: str) -> ToolExecutionRecord | None: ...


class InMemoryExecutionLedger:
    """Thread-safe ledger for tests and single-process runs; not restart durable."""

    def __init__(self) -> None:
        self._records: dict[str, ToolExecutionRecord] = {}
        self._lock = RLock()

    def start(self, record: ToolExecutionRecord) -> tuple[ToolExecutionRecord, bool]:
        with self._lock:
            existing = self._records.get(record.idempotency_key)
            if existing is not None:
                _validate_identity(existing, record)
                return existing, False
            self._records[record.idempotency_key] = record
            return record, True

    def succeed(self, idempotency_key: str, result_content: str) -> ToolExecutionRecord:
        return self._transition(
            idempotency_key, ToolExecutionStatus.SUCCEEDED, result_content, None
        )

    def fail(self, idempotency_key: str, error: str) -> ToolExecutionRecord:
        return self._transition(idempotency_key, ToolExecutionStatus.FAILED, None, error)

    def load(self, idempotency_key: str) -> ToolExecutionRecord | None:
        with self._lock:
            return self._records.get(idempotency_key)

    def _transition(
        self, key: str, status: ToolExecutionStatus, result: str | None, error: str | None
    ) -> ToolExecutionRecord:
        with self._lock:
            current = self._records.get(key)
            if current is None:
                raise LookupError(f"execution record not found: {key}")
            if current.status != ToolExecutionStatus.RUNNING:
                if (
                    current.status == status
                    and current.result_content == result
                    and current.error == error
                ):
                    return current
                raise RuntimeError(f"cannot transition execution from {current.status.value}")
            updated = ToolExecutionRecord(
                current.run_id, current.tool_call_id, current.idempotency_key,
                current.tool_name, status, result, error
            )
            self._records[key] = updated
            return updated


class SQLiteExecutionLedger:
    """SQLite-backed ledger; share the database path with the Agent checkpoint store."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        self._lock = RLock()
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS tool_executions (
                    idempotency_key TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_content TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=10.0)
        connection.row_factory = sqlite3.Row
        return connection

    def start(self, record: ToolExecutionRecord) -> tuple[ToolExecutionRecord, bool]:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._check_worker_lease(connection, record.run_id)
            if connection.execute(
                """SELECT 1 FROM sqlite_schema
                   WHERE type = 'table' AND name = 'external_tool_operations'""",
            ).fetchone() and connection.execute(
                """SELECT 1 FROM external_tool_operations WHERE run_id = ? AND tool_call_id = ?""",
                (record.run_id, record.tool_call_id),
            ).fetchone():
                raise ToolOutcomeUnknown("tool call is bound to an external operation")
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO tool_executions
                (idempotency_key, run_id, tool_call_id, tool_name, status)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    record.idempotency_key,
                    record.run_id,
                    record.tool_call_id,
                    record.tool_name,
                    record.status.value,
                ),
            )
            row = connection.execute(
                "SELECT * FROM tool_executions WHERE idempotency_key = ?",
                (record.idempotency_key,),
            ).fetchone()
            existing = _from_row(row)
            _validate_identity(existing, record)
            return existing, cursor.rowcount == 1

    def succeed(self, idempotency_key: str, result_content: str) -> ToolExecutionRecord:
        return self._transition(
            idempotency_key, ToolExecutionStatus.SUCCEEDED, result_content, None
        )

    def fail(self, idempotency_key: str, error: str) -> ToolExecutionRecord:
        return self._transition(idempotency_key, ToolExecutionStatus.FAILED, None, error)

    def load(self, idempotency_key: str) -> ToolExecutionRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM tool_executions WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
        return _from_row(row) if row else None

    def _transition(
        self, key: str, status: ToolExecutionStatus, result: str | None, error: str | None
    ) -> ToolExecutionRecord:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if _worker_lease.get() is not None:
                record = connection.execute(
                    "SELECT run_id FROM tool_executions WHERE idempotency_key = ?", (key,)
                ).fetchone()
                if record is None:
                    raise LookupError(f"execution record not found: {key}")
                self._check_worker_lease(connection, record["run_id"])
            cursor = connection.execute(
                """
                UPDATE tool_executions
                SET status = ?, result_content = ?, error = ?, updated_at = CURRENT_TIMESTAMP
                WHERE idempotency_key = ? AND status = ?
                """,
                (status.value, result, error, key, ToolExecutionStatus.RUNNING.value),
            )
            if cursor.rowcount == 0:
                row = connection.execute(
                    "SELECT * FROM tool_executions WHERE idempotency_key = ?", (key,)
                ).fetchone()
                if row is None:
                    raise LookupError(f"execution record not found: {key}")
                current = _from_row(row)
                if (
                    current.status == status
                    and current.result_content == result
                    and current.error == error
                ):
                    return current
                raise RuntimeError(f"cannot transition execution from {current.status.value}")
            row = connection.execute(
                "SELECT * FROM tool_executions WHERE idempotency_key = ?", (key,)
            ).fetchone()
            return _from_row(row)

    def _check_worker_lease(self, connection: sqlite3.Connection, run_id: str) -> None:
        verify_sqlite_worker_lease(connection, Path(self.database), run_id)


def has_sqlite_worker_lease_context() -> bool:
    return _worker_lease.get() is not None


def require_sqlite_worker_lease(database: str) -> WorkerLease:
    context = _worker_lease.get()
    if context is None or context[0] != Path(database).resolve():
        raise CheckpointLeaseRejected("a same-database SQLite Worker lease is required")
    return context[1]


def verify_sqlite_worker_lease(
    connection: sqlite3.Connection, path: Path, run_id: str | None,
) -> bool:
    """Check the existing worker context inside the caller's SQLite write transaction."""
    context = _worker_lease.get()
    if context is None:
        return False
    database, lease = context
    if database != path.resolve() or lease.run_id != run_id:
        raise CheckpointLeaseRejected("SQLite store does not match the worker lease")
    current = connection.execute(
        """
        SELECT 1 FROM worker_leases
        WHERE run_id = ? AND owner_id = ? AND fencing_token = ? AND expires_at > ?
        """,
        (run_id, lease.owner_id, lease.fencing_token, time.time()),
    ).fetchone()
    if current is None:
        raise CheckpointLeaseRejected("worker lease is stale")
    return True


def _validate_identity(existing: ToolExecutionRecord, requested: ToolExecutionRecord) -> None:
    if (existing.run_id, existing.tool_call_id, existing.tool_name) != (
        requested.run_id, requested.tool_call_id, requested.tool_name
    ):
        raise ValueError("idempotency key is already associated with a different tool call")


def _from_row(row: sqlite3.Row) -> ToolExecutionRecord:
    return ToolExecutionRecord(
        run_id=row["run_id"],
        tool_call_id=row["tool_call_id"],
        idempotency_key=row["idempotency_key"],
        tool_name=row["tool_name"],
        status=ToolExecutionStatus(row["status"]),
        result_content=row["result_content"],
        error=row["error"],
    )
