"""Persistent, per-Agent memory storage for the local single-operator console."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

_AGENT_ID = re.compile(r"[a-f0-9]{32}")
_MAX_CONTENT = 8_000
_MAX_SOURCE = 200
_MAX_QUERY = 200
_MAX_RESULTS = 20


@dataclass(frozen=True, slots=True)
class MemoryEntry:
    id: str
    agent_id: str
    content: str
    source: str | None
    created_at: str
    updated_at: str


class SQLiteMemoryStore:
    """Explicitly managed durable memories isolated by Agent ID."""

    def __init__(self, database: Path) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_memories (
                    id TEXT PRIMARY KEY,
                    agent_id TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_memories_created "
                "ON agent_memories(agent_id, created_at DESC, id)"
            )

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _agent(agent_id: str) -> str:
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id must be a 32-character lowercase hexadecimal ID")
        return agent_id

    @staticmethod
    def _text(value: str, field: str, limit: int) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f"{field} must be non-empty text up to {limit} characters")
        return value.strip()

    def add(self, agent_id: str, content: str, source: str | None = None) -> MemoryEntry:
        agent_id = self._agent(agent_id)
        content = self._text(content, "content", _MAX_CONTENT)
        if source is not None:
            source = self._text(source, "source", _MAX_SOURCE)
        memory_id = uuid4().hex
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO agent_memories(id, agent_id, content, source) VALUES (?, ?, ?, ?)",
                (memory_id, agent_id, content, source),
            )
            row = db.execute(
                "SELECT * FROM agent_memories WHERE id = ?", (memory_id,)
            ).fetchone()
        return self._entry(row)

    def list(self, agent_id: str, limit: int = 20) -> list[MemoryEntry]:
        agent_id = self._agent(agent_id)
        if type(limit) is not int or not 1 <= limit <= _MAX_RESULTS:
            raise ValueError(f"limit must be between 1 and {_MAX_RESULTS}")
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM agent_memories WHERE agent_id = ? "
                "ORDER BY created_at DESC, id LIMIT ?",
                (agent_id, limit),
            ).fetchall()
        return [self._entry(row) for row in rows]

    def search(self, agent_id: str, query: str, limit: int = 10) -> list[MemoryEntry]:
        agent_id = self._agent(agent_id)
        query = self._text(query, "query", _MAX_QUERY)
        if type(limit) is not int or not 1 <= limit <= _MAX_RESULTS:
            raise ValueError(f"limit must be between 1 and {_MAX_RESULTS}")
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM agent_memories WHERE agent_id = ? "
                "AND (content LIKE ? ESCAPE '\\\\' OR source LIKE ? ESCAPE '\\\\') "
                "ORDER BY CASE WHEN content LIKE ? ESCAPE '\\\\' THEN 0 ELSE 1 END, "
                "created_at DESC, id LIMIT ?",
                (agent_id, f"%{escaped}%", f"%{escaped}%", f"%{escaped}%", limit),
            ).fetchall()
        return [self._entry(row) for row in rows]

    def delete(self, agent_id: str, memory_id: str) -> bool:
        agent_id = self._agent(agent_id)
        if not isinstance(memory_id, str) or not re.fullmatch(r"[a-f0-9]{32}", memory_id):
            raise ValueError("memory_id must be a 32-character lowercase hexadecimal ID")
        with closing(self._connect()) as db, db:
            cursor = db.execute(
                "DELETE FROM agent_memories WHERE agent_id = ? AND id = ?",
                (agent_id, memory_id),
            )
        return cursor.rowcount == 1

    @staticmethod
    def _entry(row: sqlite3.Row) -> MemoryEntry:
        return MemoryEntry(
            id=row["id"],
            agent_id=row["agent_id"],
            content=row["content"],
            source=row["source"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
