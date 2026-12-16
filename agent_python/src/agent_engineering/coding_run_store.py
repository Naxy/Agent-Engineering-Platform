"""SQLite persistence for durable Coding Agent run and operation records."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

from agent_engineering.durable_coding import CodingOperationRecord, CodingRunRecord
from agent_engineering.worker import WorkerLease


class CodingRunStoreError(RuntimeError):
    """Base error for coding-run persistence."""


class CodingRunStoreConflict(CodingRunStoreError):
    """Raised when a create or optimistic version check conflicts."""


class CodingRunLeaseRejected(CodingRunStoreError):
    """Raised when a write is not protected by the current run lease."""


class CodingRunStore(Protocol):
    """Persistence contract for coding workflow records."""

    def create_run(self, record: CodingRunRecord) -> CodingRunRecord: ...

    def load_run(self, run_id: str) -> CodingRunRecord | None: ...

    def save_run_fenced(
        self, record: CodingRunRecord, lease: WorkerLease, *, expected_version: int,
        now: float | None = None,
    ) -> CodingRunRecord: ...

    def create_operation_fenced(
        self, record: CodingOperationRecord, lease: WorkerLease, *, now: float | None = None,
    ) -> CodingOperationRecord: ...

    def save_operation_fenced(
        self, record: CodingOperationRecord, lease: WorkerLease, *, expected_version: int,
        now: float | None = None,
    ) -> CodingOperationRecord: ...

    def load_operation(self, operation_id: str) -> CodingOperationRecord | None: ...

    def list_operations(self, run_id: str) -> tuple[CodingOperationRecord, ...]: ...


class SQLiteCodingRunStore:
    """SQLite store with optimistic versions and transactionally fenced mutations.

    The `worker_leases` table is shared with SQLiteWorkerLeaseStore. Lease validation
    and each mutation execute under the same BEGIN IMMEDIATE transaction.
    """

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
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
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS coding_runs (
                    run_id TEXT PRIMARY KEY,
                    repository_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    record_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS coding_operations (
                    operation_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    version INTEGER NOT NULL,
                    record_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(run_id, sequence),
                    FOREIGN KEY(run_id) REFERENCES coding_runs(run_id)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_coding_operations_run "
                "ON coding_operations(run_id, sequence)"
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def create_run(self, record: CodingRunRecord) -> CodingRunRecord:
        """Insert an initial version-zero record exactly once, before worker ownership."""
        if record.version != 0:
            raise CodingRunStoreConflict("new coding run must start at version 0")
        if (
            record.status.value != "queued"
            or record.proposal is not None
            or record.approval is not None
        ):
            raise CodingRunStoreConflict(
                "new coding run must be queued without proposal or approval snapshots"
            )
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT record_json FROM coding_runs WHERE run_id = ?", (record.run_id,)
            ).fetchone()
            if existing is not None:
                persisted = CodingRunRecord.from_json(existing["record_json"])
                if (
                    persisted.repository_id == record.repository_id
                    and persisted.request == record.request
                ):
                    return persisted
                raise CodingRunStoreConflict(
                    f"run_id is already bound to a different request: {record.run_id}"
                )
            lease = connection.execute(
                "SELECT expires_at FROM worker_leases WHERE run_id = ?",
                (record.run_id,),
            ).fetchone()
            if lease is not None and float(lease["expires_at"]) > _now_timestamp():
                raise CodingRunLeaseRejected(
                    f"cannot create an unfenced coding run while a lease is active: {record.run_id}"
                )
            connection.execute(
                """
                INSERT INTO coding_runs(
                    run_id, repository_id, version, record_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.run_id, record.repository_id, record.version, record.to_json(),
                    record.created_at.isoformat(), record.updated_at.isoformat(),
                ),
            )
        return record

    def load_run(self, run_id: str) -> CodingRunRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT record_json FROM coding_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return CodingRunRecord.from_json(row["record_json"]) if row else None

    def save_run_fenced(
        self,
        record: CodingRunRecord,
        lease: WorkerLease,
        *,
        expected_version: int,
        now: float | None = None,
    ) -> CodingRunRecord:
        timestamp = _now_timestamp() if now is None else _validate_now(now)
        if lease.run_id != record.run_id:
            raise CodingRunLeaseRejected("lease run_id does not match coding run")
        if record.version != expected_version + 1:
            raise CodingRunStoreConflict("record version must equal expected_version + 1")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            _assert_current_lease(connection, lease, timestamp)
            intervention_table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_run_interventions'"
            ).fetchone()
            if intervention_table is not None and record.status.value != "cancelled":
                cancellation = connection.execute(
                    """
                    SELECT 1 FROM agent_run_interventions
                    WHERE run_id = ? AND kind = 'cancel' AND decision IS NULL
                    """,
                    (record.run_id,),
                ).fetchone()
                if cancellation is not None:
                    raise CodingRunStoreConflict("operator cancellation is pending")
            row = connection.execute(
                "SELECT version FROM coding_runs WHERE run_id = ?", (record.run_id,)
            ).fetchone()
            if row is None:
                raise CodingRunStoreConflict(f"coding run does not exist: {record.run_id}")
            actual = int(row["version"])
            if actual != expected_version:
                raise CodingRunStoreConflict(
                    f"stale coding run {record.run_id}: "
                    f"expected {expected_version}, actual {actual}"
                )
            previous_row = connection.execute(
                "SELECT record_json FROM coding_runs WHERE run_id = ?", (record.run_id,)
            ).fetchone()
            previous = CodingRunRecord.from_json(previous_row["record_json"])
            _assert_run_transition(previous, record)
            cursor = connection.execute(
                """
                UPDATE coding_runs
                SET repository_id = ?, version = ?, record_json = ?, updated_at = ?
                WHERE run_id = ? AND version = ?
                """,
                (
                    record.repository_id, record.version, record.to_json(),
                    record.updated_at.isoformat(), record.run_id, expected_version,
                ),
            )
            if cursor.rowcount != 1:
                raise CodingRunStoreConflict(f"coding run version changed: {record.run_id}")
        return record

    def create_operation_fenced(
        self,
        record: CodingOperationRecord,
        lease: WorkerLease,
        *,
        now: float | None = None,
    ) -> CodingOperationRecord:
        timestamp = _now_timestamp() if now is None else _validate_now(now)
        if record.version != 0:
            raise CodingRunStoreConflict("new coding operation must start at version 0")
        if record.status.value != "intent" or record.result_json is not None:
            raise CodingRunStoreConflict(
                "new coding operation must be an intent without result evidence"
            )
        if lease.run_id != record.run_id:
            raise CodingRunLeaseRejected("lease run_id does not match coding operation")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            _assert_current_lease(connection, lease, timestamp)
            parent = connection.execute(
                "SELECT 1 FROM coding_runs WHERE run_id = ?", (record.run_id,)
            ).fetchone()
            if parent is None:
                raise CodingRunStoreConflict(f"coding run does not exist: {record.run_id}")
            existing = connection.execute(
                "SELECT record_json FROM coding_operations WHERE operation_id = ?",
                (record.operation_id,),
            ).fetchone()
            if existing is not None:
                persisted = CodingOperationRecord.from_json(existing["record_json"])
                if (
                    persisted.run_id == record.run_id
                    and persisted.task_id == record.task_id
                    and persisted.kind == record.kind
                    and persisted.sequence == record.sequence
                    and persisted.input_fingerprint == record.input_fingerprint
                ):
                    return persisted
                raise CodingRunStoreConflict(
                    f"operation_id is already bound to a different operation: {record.operation_id}"
                )
            try:
                connection.execute(
                    """
                    INSERT INTO coding_operations(
                        operation_id, run_id, sequence, version, record_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.operation_id, record.run_id, record.sequence, record.version,
                        record.to_json(),
                        record.created_at.isoformat(),
                        record.updated_at.isoformat(),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise CodingRunStoreConflict(
                    f"coding operation or run sequence already exists: {record.operation_id}"
                ) from exc
        return record

    def save_operation_fenced(
        self,
        record: CodingOperationRecord,
        lease: WorkerLease,
        *,
        expected_version: int,
        now: float | None = None,
    ) -> CodingOperationRecord:
        timestamp = _now_timestamp() if now is None else _validate_now(now)
        if lease.run_id != record.run_id:
            raise CodingRunLeaseRejected("lease run_id does not match coding operation")
        if record.version != expected_version + 1:
            raise CodingRunStoreConflict("record version must equal expected_version + 1")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            _assert_current_lease(connection, lease, timestamp)
            row = connection.execute(
                "SELECT version FROM coding_operations WHERE operation_id = ? AND run_id = ?",
                (record.operation_id, record.run_id),
            ).fetchone()
            if row is None:
                raise CodingRunStoreConflict(
                    f"coding operation does not exist: {record.operation_id}"
                )
            actual = int(row["version"])
            if actual != expected_version:
                raise CodingRunStoreConflict(
                    f"stale coding operation {record.operation_id}: "
                    f"expected {expected_version}, actual {actual}"
                )
            previous_row = connection.execute(
                "SELECT record_json FROM coding_operations WHERE operation_id = ?",
                (record.operation_id,),
            ).fetchone()
            previous = CodingOperationRecord.from_json(previous_row["record_json"])
            _assert_operation_transition(previous, record)
            cursor = connection.execute(
                """
                UPDATE coding_operations
                SET version = ?, record_json = ?, updated_at = ?
                WHERE operation_id = ? AND run_id = ? AND version = ?
                """,
                (
                    record.version, record.to_json(), record.updated_at.isoformat(),
                    record.operation_id, record.run_id, expected_version,
                ),
            )
            if cursor.rowcount != 1:
                raise CodingRunStoreConflict(
                    f"coding operation version changed: {record.operation_id}"
                )
        return record

    def load_operation(self, operation_id: str) -> CodingOperationRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT record_json FROM coding_operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
        return CodingOperationRecord.from_json(row["record_json"]) if row else None

    def list_operations(self, run_id: str) -> tuple[CodingOperationRecord, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT record_json FROM coding_operations WHERE run_id = ? ORDER BY sequence",
                (run_id,),
            ).fetchall()
        return tuple(CodingOperationRecord.from_json(row["record_json"]) for row in rows)


def _assert_run_transition(
    previous: CodingRunRecord, candidate: CodingRunRecord
) -> None:
    proposal = (
        candidate.proposal
        if previous.proposal is None and candidate.proposal is not None
        else None
    )
    approval = (
        candidate.approval
        if previous.approval is None and candidate.approval is not None
        else None
    )
    try:
        expected = previous.transition(
            candidate.status,
            proposal=proposal,
            approval=approval,
            phase=candidate.phase,
            now=candidate.updated_at,
        )
    except ValueError as exc:
        raise CodingRunStoreConflict(f"invalid persisted run transition: {exc}") from exc
    if expected != candidate:
        raise CodingRunStoreConflict(
            "coding run update changes immutable fields or violates transition invariants"
        )


def _assert_operation_transition(
    previous: CodingOperationRecord, candidate: CodingOperationRecord
) -> None:
    result = None
    if candidate.result_json is not None and candidate.result_json != previous.result_json:
        result = json.loads(candidate.result_json)
    try:
        expected = previous.transition(
            candidate.status, result=result, now=candidate.updated_at
        )
    except ValueError as exc:
        raise CodingRunStoreConflict(
            f"invalid persisted operation transition: {exc}"
        ) from exc
    if expected != candidate:
        raise CodingRunStoreConflict(
            "coding operation update changes immutable fields or violates transition invariants"
        )


def _assert_current_lease(
    connection: sqlite3.Connection, lease: WorkerLease, timestamp: float
) -> None:
    row = connection.execute(
        """
        SELECT owner_id, expires_at, fencing_token
        FROM worker_leases WHERE run_id = ?
        """,
        (lease.run_id,),
    ).fetchone()
    if (
        row is None
        or row["owner_id"] != lease.owner_id
        or int(row["fencing_token"]) != lease.fencing_token
        or float(row["expires_at"]) <= timestamp
        or lease.expires_at <= timestamp
    ):
        raise CodingRunLeaseRejected(
            f"worker lease is not current for run: {lease.run_id}"
        )


def _now_timestamp() -> float:
    from datetime import UTC, datetime

    return datetime.now(UTC).timestamp()


def _validate_now(value: float) -> float:
    import math

    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError("now must be a finite timestamp")
    return float(value)
