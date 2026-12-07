"""Durable external operation evidence in the existing single-host SQLite database."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from agent_engineering.checkpoint import CheckpointLeaseRejected
from agent_engineering.execution import ToolExecutionContext, verify_sqlite_worker_lease

MAX_DOCUMENT_BYTES = 65536


def _identifier(value: str) -> None:
    if not isinstance(value, str) or not value or len(value) > 128 or not value.isprintable():
        raise ValueError("invalid external operation identifier")


def _is_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def canonical_json(value: Any, limit: int = MAX_DOCUMENT_BYTES) -> str:
    def validate(node: Any, depth: int = 0) -> None:
        if depth > 32:
            raise ValueError("external operation document is too deeply nested")
        if isinstance(node, dict):
            for name, child in node.items():
                if type(name) is not str:
                    raise ValueError("external document fields must be strings")
                validate(child, depth + 1)
        elif isinstance(node, (list, tuple)):
            for child in node:
                validate(child, depth + 1)
        elif type(node) is float:
            if not math.isfinite(node):
                raise ValueError("external document cannot contain a non-finite number")
        elif node is not None and type(node) not in (str, bool, int):
            raise ValueError("external operation requires JSON-compatible data")

    validate(value)
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(encoded.encode()) > limit:
        raise ValueError("external operation document exceeds its size limit")
    return encoded


class OperationState(StrEnum):
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    INTENT_RECORDED = "intent_recorded"
    EXECUTING = "executing"
    SUCCEEDED = "succeeded"
    FAILED_NO_EFFECT = "failed_no_effect"
    OUTCOME_UNKNOWN = "outcome_unknown"
    RECONCILIATION_REQUIRED = "reconciliation_required"
    REJECTED = "rejected"
    APPROVAL_EXPIRED = "approval_expired"
    CANCELLED_BEFORE_DISPATCH = "cancelled_before_dispatch"


@dataclass(frozen=True, slots=True)
class ExternalToolScope:
    """An already authenticated and authorized principal, bound to one tenant and run.

    Only trusted host code constructs this value. Administrative access must be
    established by the host independently of Agent execution authorization.
    """

    tenant_id: str
    actor_id: str
    run_id: str
    administer: bool = False

    def __post_init__(self) -> None:
        for value in (self.tenant_id, self.actor_id, self.run_id):
            _identifier(value)


@dataclass(frozen=True, slots=True)
class OperationIdentity:
    tenant_id: str
    run_id: str
    tool_call_id: str
    tool_name: str
    contract_version: str
    target_key: str
    payload_digest: str

    def __post_init__(self) -> None:
        for value in (
            self.tenant_id,
            self.run_id,
            self.tool_call_id,
            self.tool_name,
            self.contract_version,
        ):
            _identifier(value)
        if not _is_digest(self.target_key) or not _is_digest(self.payload_digest):
            raise ValueError("invalid external operation digest")

    @property
    def operation_id(self) -> str:
        return hashlib.sha256(
            canonical_json([self.tenant_id, self.run_id, self.tool_call_id]).encode()
        ).hexdigest()

    @classmethod
    def create(
        cls,
        scope: ExternalToolScope,
        context: ToolExecutionContext,
        tool_name: str,
        contract_version: str,
        canonical_payload: str,
        target_scope: str,
    ) -> OperationIdentity:
        if scope.run_id != context.run_id:
            raise ValueError("external operation is outside the authorized run")
        key = hashlib.sha256(
            canonical_json([scope.tenant_id, target_scope, context.idempotency_key]).encode()
        ).hexdigest()
        return cls(
            scope.tenant_id,
            scope.run_id,
            context.tool_call_id,
            tool_name,
            contract_version,
            key,
            hashlib.sha256(canonical_payload.encode()).hexdigest(),
        )


@dataclass(frozen=True, slots=True)
class ExternalOutcome:
    """Allowlisted target evidence. The adapter supplies only sanitized result data."""

    state: OperationState
    evidence_digest: str | None = None
    result: Any = None
    quiescent: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.state, OperationState) or self.state not in (
            OperationState.SUCCEEDED,
            OperationState.FAILED_NO_EFFECT,
            OperationState.OUTCOME_UNKNOWN,
        ):
            raise ValueError("invalid target evidence state")
        if (
            self.state is not OperationState.OUTCOME_UNKNOWN or self.evidence_digest is not None
        ) and not _is_digest(self.evidence_digest):
            raise ValueError("authoritative evidence requires a SHA-256 reference")
        if self.state is OperationState.FAILED_NO_EFFECT and not self.quiescent:
            raise ValueError("no-effect evidence must establish quiescence")
        if self.state is not OperationState.SUCCEEDED and self.result is not None:
            raise ValueError("only successful evidence can carry a result")


@dataclass(frozen=True, slots=True)
class ExternalOperation:
    operation_id: str
    state: OperationState
    version: int
    attempt: int
    result_content: str | None
    retention_seconds: float | None = None
    retention_expires_at: float | None = None

    def retention_active(self, now: float) -> bool:
        return self.retention_seconds is None or (
            self.retention_expires_at is not None and now < self.retention_expires_at
        )


@dataclass(frozen=True, slots=True)
class ExternalOperationReview:
    operation: ExternalOperation
    tool_name: str
    contract_version: str
    payload_digest: str
    approval_expires_at: float | None
    approval_policy_version: str


@dataclass(frozen=True, slots=True)
class ExternalAuditEvent:
    version: int
    actor_id: str
    state: OperationState
    evidence_digest: str | None
    recorded_at: float
    approval_expires_at: float | None
    dispatch_owner: str | None
    dispatch_token: int | None


class ExternalOperationConflict(RuntimeError):
    pass


_OPERATIONS = "external_tool_operations"
_ALLOWED_STATES = ", ".join(repr(state.value) for state in OperationState)
_SCHEMA = (
    """CREATE TABLE external_tool_schema (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        version INTEGER NOT NULL CHECK (version = 1)
    ) STRICT""",
    f"""CREATE TABLE {_OPERATIONS} (
        operation_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, actor_id TEXT NOT NULL,
        run_id TEXT NOT NULL, tool_call_id TEXT NOT NULL, tool_name TEXT NOT NULL,
        contract_version TEXT NOT NULL, target_key TEXT NOT NULL UNIQUE,
        payload_digest TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ({_ALLOWED_STATES})),
        version INTEGER NOT NULL CHECK (version >= 1),
        attempt INTEGER NOT NULL CHECK (attempt >= 0),
        approval_required INTEGER NOT NULL CHECK (approval_required IN (0, 1)),
        approval_policy_version TEXT NOT NULL,
        approval_expires_at REAL, worker_owner TEXT, worker_token INTEGER, result_content TEXT,
        created_at REAL NOT NULL, updated_at REAL NOT NULL,
        UNIQUE (tenant_id, run_id, tool_call_id),
        UNIQUE (tenant_id, operation_id)
    ) STRICT""",
    """CREATE TABLE external_tool_events (
        tenant_id TEXT NOT NULL, operation_id TEXT NOT NULL, version INTEGER NOT NULL,
        actor_id TEXT NOT NULL, state TEXT NOT NULL, evidence_digest TEXT,
        recorded_at REAL NOT NULL, approval_expires_at REAL,
        dispatch_owner TEXT, dispatch_token INTEGER,
        PRIMARY KEY (operation_id, version),
        FOREIGN KEY (tenant_id, operation_id)
            REFERENCES external_tool_operations (tenant_id, operation_id)
    ) STRICT""",
    *(
        f"""CREATE TRIGGER external_tool_events_no_{action.lower()} BEFORE {action}
        ON external_tool_events BEGIN SELECT RAISE(ABORT, 'immutable external evidence'); END"""
        for action in ("UPDATE", "DELETE")
    ),
)
_V2_METADATA = _SCHEMA[0].replace("version = 1", "version = 2")
_RETENTION_COLUMNS = (
    "retention_seconds REAL CHECK (retention_seconds > 0)",
    "retention_expires_at REAL",
    "retention_bound INTEGER NOT NULL DEFAULT 0 CHECK (retention_bound IN (0, 1))",
)


def _add_retention_columns(db: sqlite3.Connection) -> None:
    for column in _RETENTION_COLUMNS:
        db.execute(f"ALTER TABLE external_tool_operations ADD COLUMN {column}")


def _v2_catalog() -> set[str]:
    # Use SQLite's own catalog formatting for ALTER TABLE on this runtime.
    with closing(sqlite3.connect(":memory:")) as reference:
        reference.execute(_SCHEMA[1])
        _add_retention_columns(reference)
        (operations,) = reference.execute(
            "SELECT sql FROM sqlite_schema WHERE name = ?",
            (_OPERATIONS,),
        ).fetchone()
    return {_V2_METADATA, operations, *_SCHEMA[2:]}


class SQLiteExternalToolLedger:
    """Serialize local state transitions; the ledger never invokes a target."""

    def __init__(self, database: str | Path) -> None:
        if str(database) in ("", ":memory:"):
            raise ValueError("external tools require a persistent database")
        self.path = Path(database).resolve()
        with self._transaction() as db:
            existing = db.execute(
                "SELECT name, sql FROM sqlite_schema WHERE name GLOB 'external_tool_*'"
            ).fetchall()
            catalog = {row["sql"] for row in existing}
            if not catalog:
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute("INSERT INTO external_tool_schema VALUES (1, 1)")
                catalog = set(_SCHEMA)
            if catalog == set(_SCHEMA) and self._schema_version(db) == [(1, 1)]:
                _add_retention_columns(db)
                db.execute("DROP TABLE external_tool_schema")
                db.execute(_V2_METADATA)
                db.execute("INSERT INTO external_tool_schema VALUES (1, 2)")
            elif catalog != _v2_catalog() or self._schema_version(db) != [(1, 2)]:
                raise ExternalOperationConflict("unsupported external tool ledger schema")

    @staticmethod
    def _schema_version(db: sqlite3.Connection) -> list[tuple]:
        return [tuple(row) for row in db.execute("SELECT * FROM external_tool_schema")]

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        mode = "rwc" if write else "ro"
        with closing(
            sqlite3.connect(
                f"{self.path.as_uri()}?mode={mode}",
                uri=True,
                timeout=2,
                isolation_level=None,
            )
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with db:
                yield db

    def _worker(self, db: sqlite3.Connection, scope: ExternalToolScope):
        from agent_engineering.execution import require_sqlite_worker_lease

        if not verify_sqlite_worker_lease(db, self.path, scope.run_id):
            raise CheckpointLeaseRejected("an external operation requires a current SQLite Worker")
        return require_sqlite_worker_lease(str(self.path))

    @staticmethod
    def _row(db: sqlite3.Connection, scope: ExternalToolScope, operation_id: str):
        return db.execute(
            """SELECT * FROM external_tool_operations
               WHERE tenant_id = ? AND run_id = ? AND operation_id = ?""",
            (scope.tenant_id, scope.run_id, operation_id),
        ).fetchone()

    @staticmethod
    def _record(row: sqlite3.Row) -> ExternalOperation:
        return ExternalOperation(
            row["operation_id"],
            OperationState(row["state"]),
            row["version"],
            row["attempt"],
            row["result_content"],
            row["retention_seconds"],
            row["retention_expires_at"],
        )

    def load(self, scope: ExternalToolScope, operation_id: str) -> ExternalOperation | None:
        with self._transaction(write=False) as db:
            row = self._row(db, scope, operation_id)
            return self._record(row) if row is not None else None

    def inspect(
        self,
        scope: ExternalToolScope,
        operation_id: str,
    ) -> ExternalOperationReview | None:
        if not scope.administer:
            raise ExternalOperationConflict("external operation unavailable")
        with self._transaction(write=False) as db:
            row = self._row(db, scope, operation_id)
            if row is None:
                return None
            return ExternalOperationReview(
                self._record(row),
                row["tool_name"],
                row["contract_version"],
                row["payload_digest"],
                row["approval_expires_at"],
                row["approval_policy_version"],
            )

    def audit(
        self,
        scope: ExternalToolScope,
        operation_id: str,
        *,
        after_version: int = 0,
        limit: int = 50,
    ) -> tuple[ExternalAuditEvent, ...]:
        if not scope.administer:
            raise ExternalOperationConflict("external operation unavailable")
        if (
            type(limit) is not int
            or not 1 <= limit <= 200
            or (type(after_version) is not int or not 0 <= after_version < 2**63)
        ):
            raise ValueError("invalid external audit page")
        with self._transaction(write=False) as db:
            if self._row(db, scope, operation_id) is None:
                return ()
            return tuple(
                ExternalAuditEvent(
                    row["version"],
                    row["actor_id"],
                    OperationState(row["state"]),
                    row["evidence_digest"],
                    row["recorded_at"],
                    row["approval_expires_at"],
                    row["dispatch_owner"],
                    row["dispatch_token"],
                )
                for row in db.execute(
                    """SELECT * FROM external_tool_events WHERE tenant_id = ? AND operation_id = ?
                       AND version > ? ORDER BY version LIMIT ?""",
                    (scope.tenant_id, operation_id, after_version, limit),
                )
            )

    def register(
        self,
        scope: ExternalToolScope,
        identity: OperationIdentity,
        *,
        approval: bool,
        approval_policy_version: str = "v1",
        retention_seconds: float | None = None,
    ) -> ExternalOperation:
        if (identity.tenant_id, identity.run_id) != (scope.tenant_id, scope.run_id):
            raise ExternalOperationConflict("external operation unavailable")
        _identifier(approval_policy_version)
        if retention_seconds is not None and (
            not math.isfinite(retention_seconds) or retention_seconds <= 0
        ):
            raise ValueError("invalid external tool key retention")
        with self._transaction() as db:
            self._worker(db, scope)
            row = self._row(db, scope, identity.operation_id)
            same_identity = (
                identity.tool_name,
                identity.contract_version,
                identity.target_key,
                identity.payload_digest,
                scope.actor_id,
                int(approval),
                approval_policy_version,
            )
            if row is not None:
                if (
                    tuple(
                        row[key]
                        for key in (
                            "tool_name",
                            "contract_version",
                            "target_key",
                            "payload_digest",
                            "actor_id",
                            "approval_required",
                            "approval_policy_version",
                        )
                    )
                    != same_identity
                ):
                    raise ExternalOperationConflict("external operation identity conflict")
                if not row["retention_bound"]:
                    # No historical deadline can be inferred from a current declaration.
                    db.execute(
                        """UPDATE external_tool_operations SET retention_seconds = ?,
                           retention_bound = 1 WHERE tenant_id = ? AND operation_id = ?""",
                        (retention_seconds, scope.tenant_id, identity.operation_id),
                    )
                    row = self._row(db, scope, identity.operation_id)
                elif row["retention_seconds"] != retention_seconds:
                    raise ExternalOperationConflict("external operation retention conflict")
                return self._record(row)
            if (
                db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'tool_executions'",
                ).fetchone()
                and db.execute(
                    "SELECT 1 FROM tool_executions WHERE idempotency_key = ?",
                    (
                        ToolExecutionContext.create(
                            scope.run_id, identity.tool_call_id
                        ).idempotency_key,
                    ),
                ).fetchone()
            ):
                raise ExternalOperationConflict("legacy tool execution requires separate review")
            state = OperationState.AWAITING_APPROVAL if approval else OperationState.INTENT_RECORDED
            stamp = time.time()
            deadline = stamp + 3600 if approval else None
            try:
                db.execute(
                    """INSERT INTO external_tool_operations
                       (operation_id, tenant_id, run_id, tool_call_id, tool_name, contract_version,
                        target_key, payload_digest, actor_id, approval_required,
                        approval_policy_version, state,
                        version, attempt, created_at, updated_at, approval_expires_at,
                        retention_seconds, retention_bound)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?, ?, 1)""",
                    (
                        identity.operation_id,
                        scope.tenant_id,
                        scope.run_id,
                        identity.tool_call_id,
                        *same_identity,
                        state,
                        stamp,
                        stamp,
                        deadline,
                        retention_seconds,
                    ),
                )
            except sqlite3.IntegrityError:
                raise ExternalOperationConflict("external operation identity conflict") from None
            self._audit(
                db, scope, identity.operation_id, 1, state, stamp, approval_expires_at=deadline
            )
            return ExternalOperation(identity.operation_id, state, 1, 0, None, retention_seconds)

    @staticmethod
    def _audit(
        db: sqlite3.Connection,
        scope: ExternalToolScope,
        operation_id: str,
        version: int,
        state: OperationState,
        stamp: float,
        digest: str | None = None,
        approval_expires_at: float | None = None,
        dispatch_owner: str | None = None,
        dispatch_token: int | None = None,
    ) -> None:
        db.execute(
            "INSERT INTO external_tool_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                scope.tenant_id,
                operation_id,
                version,
                scope.actor_id,
                state,
                digest,
                stamp,
                approval_expires_at,
                dispatch_owner,
                dispatch_token,
            ),
        )

    def _change(
        self,
        db: sqlite3.Connection,
        scope: ExternalToolScope,
        row: sqlite3.Row,
        state: OperationState,
        *,
        digest: str | None = None,
        result: str | None = None,
        expires: float | None = None,
        worker=None,
        now: float | None = None,
    ) -> ExternalOperation:
        version, stamp = row["version"] + 1, time.time() if now is None else now
        attempt = row["attempt"] + (worker is not None)
        retention = row["retention_seconds"]
        retention_deadline = row["retention_expires_at"]
        if worker is not None and attempt == 1 and retention is not None:
            retention_deadline = stamp + retention
        owner = worker.owner_id if worker else row["worker_owner"]
        token = worker.fencing_token if worker else row["worker_token"]
        db.execute(
            """UPDATE external_tool_operations SET state = ?, updated_at = ?, version = ?,
               attempt = ?, result_content = ?, approval_expires_at = ?, worker_owner = ?,
               worker_token = ?, retention_expires_at = ?
               WHERE tenant_id = ? AND run_id = ? AND operation_id = ?""",
            (
                state,
                stamp,
                version,
                attempt,
                result,
                expires,
                owner,
                token,
                retention_deadline,
                scope.tenant_id,
                scope.run_id,
                row["operation_id"],
            ),
        )
        self._audit(
            db, scope, row["operation_id"], version, state, stamp, digest, expires, owner, token
        )
        return ExternalOperation(
            row["operation_id"],
            state,
            version,
            attempt,
            result,
            retention,
            retention_deadline,
        )

    def _expire_pending_retry(
        self,
        db: sqlite3.Connection,
        scope: ExternalToolScope,
        row: sqlite3.Row,
        now: float,
    ) -> ExternalOperation | None:
        # Only a pending retry can be revoked here. An executing attempt may
        # still be in flight and keeps the ordinary recovery/fencing rules.
        if (
            row["attempt"]
            and row["state"]
            in (
                OperationState.AWAITING_APPROVAL,
                OperationState.APPROVED,
                OperationState.INTENT_RECORDED,
            )
            and (not row["retention_bound"] or not self._record(row).retention_active(now))
        ):
            return self._change(db, scope, row, OperationState.RECONCILIATION_REQUIRED, now=now)
        return None

    def claim(self, scope: ExternalToolScope, operation_id: str) -> ExternalOperation | None:
        with self._transaction() as db:
            worker = self._worker(db, scope)
            row = self._row(db, scope, operation_id)
            if row is None or row["actor_id"] != scope.actor_id:
                return None
            now = time.time()
            if self._expire_pending_retry(db, scope, row, now) is not None:
                return None
            if not row["retention_bound"]:
                return None
            expires = row["approval_expires_at"]
            if row["state"] == OperationState.AWAITING_APPROVAL and expires <= now:
                self._change(db, scope, row, OperationState.APPROVAL_EXPIRED)
                return None
            if row["state"] == OperationState.APPROVED:
                if expires <= now:
                    self._change(db, scope, row, OperationState.APPROVAL_EXPIRED)
                    return None
                self._change(db, scope, row, OperationState.INTENT_RECORDED, expires=expires)
                row = self._row(db, scope, operation_id)
            if row["state"] != OperationState.INTENT_RECORDED:
                return None
            if expires is not None and expires <= now:
                self._change(db, scope, row, OperationState.APPROVAL_EXPIRED)
                return None
            return self._change(
                db,
                scope,
                row,
                OperationState.EXECUTING,
                worker=worker,
                expires=expires,
                now=now,
            )

    def complete(
        self,
        scope: ExternalToolScope,
        claim: ExternalOperation,
        outcome: ExternalOutcome,
        *,
        limit: int = MAX_DOCUMENT_BYTES,
    ) -> ExternalOperation:
        result = (
            canonical_json(outcome.result, limit)
            if outcome.state == OperationState.SUCCEEDED
            else None
        )
        with self._transaction() as db:
            worker = self._worker(db, scope)
            row = self._row(db, scope, claim.operation_id)
            if (
                row is None
                or row["actor_id"] != scope.actor_id
                or (
                    row["version"],
                    row["state"],
                    row["worker_owner"],
                    row["worker_token"],
                )
                != (claim.version, OperationState.EXECUTING, worker.owner_id, worker.fencing_token)
            ):
                raise ExternalOperationConflict("external dispatch claim is no longer current")
            return self._change(
                db,
                scope,
                row,
                outcome.state,
                digest=outcome.evidence_digest,
                result=result,
            )

    def approve(
        self,
        scope: ExternalToolScope,
        operation_id: str,
        payload_digest: str,
        *,
        allow: bool,
        expires_at: float,
    ) -> ExternalOperation:
        if not scope.administer:
            raise ExternalOperationConflict("external operation unavailable")
        with self._transaction() as db:
            row = self._row(db, scope, operation_id)
            if (
                row is None
                or row["state"] != OperationState.AWAITING_APPROVAL
                or (row["payload_digest"] != payload_digest or row["actor_id"] == scope.actor_id)
            ):
                raise ExternalOperationConflict("external approval unavailable")
            now = time.time()
            expired = self._expire_pending_retry(db, scope, row, now)
            if expired is not None:
                return expired
            if row["approval_expires_at"] <= now:
                return self._change(db, scope, row, OperationState.APPROVAL_EXPIRED)
            if allow and not (now < expires_at <= row["approval_expires_at"]):
                raise ValueError("invalid external approval expiry")
            state = OperationState.APPROVED if allow else OperationState.REJECTED
            return self._change(
                db,
                scope,
                row,
                state,
                digest=payload_digest,
                expires=expires_at if allow else None,
            )

    def recover(self, scope: ExternalToolScope, operation: ExternalOperation) -> ExternalOperation:
        """A replacement Worker can classify an orphaned dispatch as uncertain."""
        with self._transaction() as db:
            worker = self._worker(db, scope)
            row = self._row(db, scope, operation.operation_id)
            if row is None or row["actor_id"] != scope.actor_id:
                raise ExternalOperationConflict("external operation unavailable")
            if row["state"] != OperationState.EXECUTING or (
                row["worker_owner"],
                row["worker_token"],
            ) == (worker.owner_id, worker.fencing_token):
                return self._record(row)
            return self._change(db, scope, row, OperationState.OUTCOME_UNKNOWN)

    def reconcile(
        self,
        scope: ExternalToolScope,
        operation: ExternalOperation,
        outcome: ExternalOutcome,
        *,
        limit: int = MAX_DOCUMENT_BYTES,
    ) -> ExternalOperation:
        result = (
            canonical_json(outcome.result, limit)
            if outcome.state == OperationState.SUCCEEDED
            else None
        )
        with self._transaction() as db:
            if not scope.administer:
                self._worker(db, scope)
            row = self._row(db, scope, operation.operation_id)
            if (
                row is None
                or row["version"] != operation.version
                or row["state"]
                not in (
                    OperationState.OUTCOME_UNKNOWN,
                    OperationState.RECONCILIATION_REQUIRED,
                )
            ):
                raise ExternalOperationConflict("external reconciliation unavailable")
            if not scope.administer and row["actor_id"] != scope.actor_id:
                raise ExternalOperationConflict("external reconciliation unavailable")
            if not scope.administer and (
                not row["retention_bound"] or not self._record(row).retention_active(time.time())
            ):
                outcome = ExternalOutcome(OperationState.OUTCOME_UNKNOWN)
                result = None
            state = (
                OperationState.RECONCILIATION_REQUIRED
                if outcome.state == OperationState.OUTCOME_UNKNOWN
                else outcome.state
            )
            if row["state"] == state:
                return self._record(row)
            return self._change(
                db,
                scope,
                row,
                state,
                digest=outcome.evidence_digest,
                result=result,
            )

    def cancel(self, scope: ExternalToolScope, operation_id: str) -> ExternalOperation:
        if not scope.administer:
            raise ExternalOperationConflict("external operation unavailable")
        with self._transaction() as db:
            row = self._row(db, scope, operation_id)
            if (
                row is None
                or row["attempt"]
                or row["state"]
                not in (
                    OperationState.AWAITING_APPROVAL,
                    OperationState.APPROVED,
                    OperationState.INTENT_RECORDED,
                )
            ):
                raise ExternalOperationConflict("pre-dispatch cancellation unavailable")
            return self._change(db, scope, row, OperationState.CANCELLED_BEFORE_DISPATCH)

    def require_manual_review(
        self,
        scope: ExternalToolScope,
        operation_id: str,
    ) -> ExternalOperation:
        if not scope.administer:
            raise ExternalOperationConflict("external operation unavailable")
        with self._transaction() as db:
            row = self._row(db, scope, operation_id)
            if row is None:
                raise ExternalOperationConflict("external reconciliation unavailable")
            expired = self._expire_pending_retry(db, scope, row, time.time())
            if expired is not None:
                return expired
            if row["state"] not in (
                OperationState.EXECUTING,
                OperationState.OUTCOME_UNKNOWN,
                OperationState.RECONCILIATION_REQUIRED,
            ):
                raise ExternalOperationConflict("external reconciliation unavailable")
            if row["state"] == OperationState.RECONCILIATION_REQUIRED:
                return self._record(row)
            if row["state"] == OperationState.EXECUTING:
                if db.execute(
                    "SELECT 1 FROM worker_leases WHERE run_id = ? AND expires_at > ?",
                    (scope.run_id, time.time()),
                ).fetchone():
                    raise ExternalOperationConflict("external operation still has an active Worker")
                self._change(db, scope, row, OperationState.OUTCOME_UNKNOWN)
                row = self._row(db, scope, operation_id)
            return self._change(db, scope, row, OperationState.RECONCILIATION_REQUIRED)

    def _authorize_retry(
        self,
        scope: ExternalToolScope,
        operation: ExternalOperation,
        *,
        tool_name: str,
        contract_version: str,
        retention_seconds: float | None,
        outcome: ExternalOutcome,
    ) -> ExternalOperation:
        if not scope.administer or outcome.state != OperationState.FAILED_NO_EFFECT:
            raise ExternalOperationConflict("retry requires authorized proof of no effect")
        with self._transaction() as db:
            row = self._row(db, scope, operation.operation_id)
            if (
                row is None
                or (
                    row["version"],
                    row["tool_name"],
                    row["contract_version"],
                    row["retention_seconds"],
                )
                != (
                    operation.version,
                    tool_name,
                    contract_version,
                    retention_seconds,
                )
                or row["state"]
                not in (
                    OperationState.RECONCILIATION_REQUIRED,
                    OperationState.FAILED_NO_EFFECT,
                )
                or not row["retention_bound"]
            ):
                raise ExternalOperationConflict("external retry unavailable")
            if (
                row["state"] == OperationState.FAILED_NO_EFFECT
                and not db.execute(
                    """SELECT 1 FROM external_tool_events
                   WHERE tenant_id = ? AND operation_id = ? AND version = ?
                     AND state = ? AND evidence_digest = ?""",
                    (
                        scope.tenant_id,
                        operation.operation_id,
                        operation.version,
                        OperationState.FAILED_NO_EFFECT,
                        outcome.evidence_digest,
                    ),
                ).fetchone()
            ):
                raise ExternalOperationConflict("retry proof does not match the recorded finding")
            now = time.time()
            if not self._record(row).retention_active(now):
                raise ExternalOperationConflict("external tool key retention expired or unverified")
            if row["approval_required"]:
                # An already approved write cannot inherit an old approval after uncertainty.
                state, deadline = OperationState.AWAITING_APPROVAL, now + 3600
            else:
                state, deadline = OperationState.INTENT_RECORDED, None
            return self._change(
                db,
                scope,
                row,
                state,
                digest=outcome.evidence_digest,
                expires=deadline,
                now=now,
            )
