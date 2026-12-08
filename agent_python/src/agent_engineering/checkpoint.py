"""Serializable Agent run state and checkpoint stores."""

from __future__ import annotations

import copy
import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from threading import RLock
from typing import Any, Protocol

from agent_engineering.context import ContextSummary
from agent_engineering.models import Message, ToolCall


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class AgentRunState:
    """A provider-neutral snapshot at a safe Agent loop boundary."""

    run_id: str
    status: RunStatus
    messages: tuple[Message, ...]
    current_turn: int = 0
    tool_call_count: int = 0
    output: str | None = None
    provider_state: dict[str, Any] = field(default_factory=dict)
    version: int = 0
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    context_summary: ContextSummary | None = None

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ValueError("run_id must not be empty")
        if self.current_turn < 0 or self.tool_call_count < 0 or self.version < 0:
            raise ValueError("counters and version must not be negative")

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status.value,
            "messages": [
                {
                    "role": message.role,
                    "content": message.content,
                    "tool_call_id": message.tool_call_id,
                    "name": message.name,
                    "tool_calls": [
                        {"id": call.id, "name": call.name, "arguments": call.arguments}
                        for call in message.tool_calls
                    ],
                }
                for message in self.messages
            ],
            "current_turn": self.current_turn,
            "tool_call_count": self.tool_call_count,
            "output": self.output,
            "provider_state": self.provider_state,
            "context_summary": (
                {
                    "text": self.context_summary.text,
                    "covered_messages": self.context_summary.covered_messages,
                }
                if self.context_summary
                else None
            ),
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentRunState:
        messages = tuple(
            Message(
                role=item["role"],
                content=item.get("content"),
                tool_call_id=item.get("tool_call_id"),
                name=item.get("name"),
                tool_calls=tuple(
                    ToolCall(
                        id=call["id"],
                        name=call["name"],
                        arguments=call["arguments"],
                    )
                    for call in item.get("tool_calls", [])
                ),
            )
            for item in data["messages"]
        )
        return cls(
            run_id=data["run_id"],
            status=RunStatus(data["status"]),
            messages=messages,
            current_turn=data["current_turn"],
            tool_call_count=data["tool_call_count"],
            output=data.get("output"),
            provider_state=data.get("provider_state", {}),
            context_summary=(
                ContextSummary(
                    text=data["context_summary"]["text"],
                    covered_messages=data["context_summary"]["covered_messages"],
                )
                if data.get("context_summary")
                else None
            ),
            version=data["version"],
            created_at=data["created_at"],
            updated_at=data["updated_at"],
        )


class CheckpointConflict(RuntimeError):
    """Raised when a checkpoint update is based on a stale version."""


class CheckpointStore(Protocol):
    """Persistence contract for Agent run snapshots."""

    def save(self, state: AgentRunState, *, expected_version: int | None = None) -> AgentRunState:
        """Persist a state and return it with its committed version."""

    def load(self, run_id: str) -> AgentRunState | None:
        """Load a run snapshot, or return None when it does not exist."""


class InMemoryCheckpointStore:
    """Thread-safe checkpoint store for tests and single-process experiments."""

    def __init__(self) -> None:
        self._states: dict[str, AgentRunState] = {}
        self._lock = RLock()

    def save(self, state: AgentRunState, *, expected_version: int | None = None) -> AgentRunState:
        with self._lock:
            current = self._states.get(state.run_id)
            actual = current.version if current else 0
            expected = state.version if expected_version is None else expected_version
            if expected != actual:
                raise CheckpointConflict(
                    f"stale checkpoint for {state.run_id}: expected {expected}, actual {actual}"
                )
            committed = _committed_state(copy.deepcopy(state), actual + 1, current)
            self._states[state.run_id] = committed
            return copy.deepcopy(committed)

    def load(self, run_id: str) -> AgentRunState | None:
        with self._lock:
            state = self._states.get(run_id)
            return copy.deepcopy(state) if state is not None else None


class SQLiteCheckpointStore:
    """SQLite-backed checkpoint store using optimistic version checks."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        self._lock = RLock()
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_checkpoints (
                    run_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=10.0)
        connection.row_factory = sqlite3.Row
        return connection

    def save(self, state: AgentRunState, *, expected_version: int | None = None) -> AgentRunState:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT version, state_json FROM agent_checkpoints WHERE run_id = ?",
                (state.run_id,),
            ).fetchone()
            actual = int(row["version"]) if row else 0
            expected = state.version if expected_version is None else expected_version
            if expected != actual:
                raise CheckpointConflict(
                    f"stale checkpoint for {state.run_id}: expected {expected}, actual {actual}"
                )
            previous = AgentRunState.from_dict(json.loads(row["state_json"])) if row else None
            committed = _committed_state(copy.deepcopy(state), actual + 1, previous)
            payload = json.dumps(committed.to_dict(), ensure_ascii=False, separators=(",", ":"))
            connection.execute(
                """
                INSERT INTO agent_checkpoints(run_id, version, state_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    version = excluded.version,
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (state.run_id, committed.version, payload, committed.updated_at),
            )
            return copy.deepcopy(committed)

    def load(self, run_id: str) -> AgentRunState | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT state_json FROM agent_checkpoints WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return AgentRunState.from_dict(json.loads(row["state_json"])) if row else None


def _committed_state(
    state: AgentRunState, version: int, previous: AgentRunState | None
) -> AgentRunState:
    return AgentRunState(
        run_id=state.run_id,
        status=state.status,
        messages=state.messages,
        current_turn=state.current_turn,
        tool_call_count=state.tool_call_count,
        output=state.output,
        provider_state=state.provider_state,
        context_summary=state.context_summary,
        version=version,
        created_at=previous.created_at if previous else state.created_at,
        updated_at=datetime.now(UTC).isoformat(),
    )


class CheckpointLeaseRejected(RuntimeError):
    """Raised when a checkpoint commit is attempted without the current run lease."""


class SQLiteFencedCheckpointStore:
    """SQLite checkpoint store that atomically validates a worker lease and commits state.

    The worker_leases and agent_checkpoints tables must live in the same SQLite database.
    Lease validation and checkpoint persistence share one BEGIN IMMEDIATE transaction, so a
    competing lease takeover cannot interleave between the ownership check and the write.
    """

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        self._lock = RLock()
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_checkpoints (
                    run_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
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

    def save(
        self, state: AgentRunState, *, expected_version: int | None = None
    ) -> AgentRunState:
        """Create an initial checkpoint exactly once, before a worker lease exists.

        Subsequent mutations must use save_fenced() so lease validation and the
        checkpoint write remain atomic. This method intentionally cannot update
        an existing checkpoint.
        """
        expected = state.version if expected_version is None else expected_version
        if expected != 0:
            raise CheckpointConflict(
                f"initial checkpoint for {state.run_id} must start at version 0"
            )
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            lease = connection.execute(
                "SELECT owner_id, expires_at FROM worker_leases WHERE run_id = ?",
                (state.run_id,),
            ).fetchone()
            if lease is not None and float(lease["expires_at"]) > datetime.now(UTC).timestamp():
                raise CheckpointLeaseRejected(
                    "cannot create an unfenced checkpoint while a worker lease "
                    f"is active: {state.run_id}"
                )
            existing = connection.execute(
                "SELECT version FROM agent_checkpoints WHERE run_id = ?",
                (state.run_id,),
            ).fetchone()
            if existing is not None:
                raise CheckpointConflict(
                    f"initial checkpoint already exists for {state.run_id}; use save_fenced"
                )
            committed = _committed_state(copy.deepcopy(state), 1, None)
            payload = json.dumps(
                committed.to_dict(), ensure_ascii=False, separators=(",", ":")
            )
            connection.execute(
                """
                INSERT INTO agent_checkpoints(run_id, version, state_json, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (state.run_id, committed.version, payload, committed.updated_at),
            )
            return copy.deepcopy(committed)

    def save_fenced(
        self,
        state: AgentRunState,
        lease: Any,
        *,
        expected_version: int | None = None,
        now: float | None = None,
    ) -> AgentRunState:
        """Commit a checkpoint only if lease owner/token are current and unexpired."""
        if now is not None and (not isinstance(now, (int, float)) or not math.isfinite(now)):
            raise ValueError("now must be a finite timestamp")
        if lease.run_id != state.run_id:
            raise CheckpointLeaseRejected("lease run_id does not match checkpoint run_id")

        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            timestamp = datetime.now(UTC).timestamp() if now is None else now
            current_lease = connection.execute(
                """
                SELECT owner_id, expires_at, fencing_token
                FROM worker_leases WHERE run_id = ?
                """,
                (state.run_id,),
            ).fetchone()
            if (
                current_lease is None
                or current_lease["owner_id"] != lease.owner_id
                or int(current_lease["fencing_token"]) != lease.fencing_token
                or float(current_lease["expires_at"]) <= timestamp
            ):
                raise CheckpointLeaseRejected(
                    f"worker lease is not current for run: {state.run_id}"
                )

            row = connection.execute(
                "SELECT version, state_json FROM agent_checkpoints WHERE run_id = ?",
                (state.run_id,),
            ).fetchone()
            actual = int(row["version"]) if row else 0
            expected = state.version if expected_version is None else expected_version
            if expected != actual:
                raise CheckpointConflict(
                    f"stale checkpoint for {state.run_id}: expected {expected}, actual {actual}"
                )

            previous = AgentRunState.from_dict(json.loads(row["state_json"])) if row else None
            committed = _committed_state(copy.deepcopy(state), actual + 1, previous)
            payload = json.dumps(
                committed.to_dict(), ensure_ascii=False, separators=(",", ":")
            )
            connection.execute(
                """
                INSERT INTO agent_checkpoints(run_id, version, state_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    version = excluded.version,
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (state.run_id, committed.version, payload, committed.updated_at),
            )
            return copy.deepcopy(committed)

    def load(
        self, run_id: str, *, connection: sqlite3.Connection | None = None,
    ) -> AgentRunState | None:
        if connection is None:
            with self._connect() as connection:
                return self.load(run_id, connection=connection)
        row = connection.execute(
            "SELECT state_json FROM agent_checkpoints WHERE run_id = ?", (run_id,),
        ).fetchone()
        return AgentRunState.from_dict(json.loads(row["state_json"])) if row else None
