"""Local, bounded SQLite FTS5 knowledge store for the Agent Workspace."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

_MAX_DOCUMENTS = 200
_MAX_TITLE_CHARS = 160
_MAX_DOCUMENT_CHARS = 20_000
_MAX_QUERY_CHARS = 500
_MAX_RESULTS = 10
_TOKEN = re.compile(r"[\w-]{2,}", re.UNICODE)


class KnowledgeStore:
    """Single-operator document store with FTS5 search and explicit deletion."""

    def __init__(self, database: Path) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS knowledge_documents ("
                "id TEXT PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL, "
                "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                "updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            try:
                db.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts "
                    "USING fts5(document_id UNINDEXED, title, content, tokenize='unicode61')"
                )
            except sqlite3.OperationalError as exc:
                raise RuntimeError("SQLite FTS5 is required for the local knowledge base") from exc
            db.execute(
                "CREATE TRIGGER IF NOT EXISTS knowledge_documents_insert "
                "AFTER INSERT ON knowledge_documents BEGIN "
                "INSERT INTO knowledge_fts(document_id, title, content) "
                "VALUES (new.id, new.title, new.content); END"
            )
            db.execute(
                "CREATE TRIGGER IF NOT EXISTS knowledge_documents_update "
                "AFTER UPDATE ON knowledge_documents BEGIN "
                "DELETE FROM knowledge_fts WHERE document_id = old.id; "
                "INSERT INTO knowledge_fts(document_id, title, content) "
                "VALUES (new.id, new.title, new.content); END"
            )
            db.execute(
                "CREATE TRIGGER IF NOT EXISTS knowledge_documents_delete "
                "AFTER DELETE ON knowledge_documents BEGIN "
                "DELETE FROM knowledge_fts WHERE document_id = old.id; END"
            )

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=5)
        db.execute("PRAGMA busy_timeout = 5000")
        return db

    @staticmethod
    def _text(value: str, field: str, limit: int) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be non-empty text")
        value = value.strip()
        if len(value) > limit:
            raise ValueError(f"{field} exceeds {limit} characters")
        if "\x00" in value:
            raise ValueError(f"{field} contains a null character")
        return value

    def add(self, title: str, content: str) -> dict:
        title = self._text(title, "title", _MAX_TITLE_CHARS)
        content = self._text(content, "content", _MAX_DOCUMENT_CHARS)
        document_id = uuid4().hex
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute("SELECT COUNT(*) FROM knowledge_documents").fetchone()[0]
            if count >= _MAX_DOCUMENTS:
                raise ValueError(f"knowledge base is limited to {_MAX_DOCUMENTS} documents")
            db.execute(
                "INSERT INTO knowledge_documents(id, title, content) VALUES (?, ?, ?)",
                (document_id, title, content),
            )
        return self.get(document_id)

    def update(self, document_id: str, title: str, content: str) -> dict:
        if not isinstance(document_id, str) or not re.fullmatch(r"[a-f0-9]{32}", document_id):
            raise ValueError("document_id is invalid")
        title = self._text(title, "title", _MAX_TITLE_CHARS)
        content = self._text(content, "content", _MAX_DOCUMENT_CHARS)
        with closing(self._connect()) as db, db:
            cursor = db.execute(
                "UPDATE knowledge_documents SET title = ?, content = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (title, content, document_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(document_id)
        return self.get(document_id)

    def get(self, document_id: str) -> dict:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT id, title, content, created_at, updated_at "
                "FROM knowledge_documents WHERE id = ?", (document_id,),
            ).fetchone()
        if row is None:
            raise KeyError(document_id)
        return dict(zip(("id", "title", "content", "created_at", "updated_at"), row, strict=True))

    def list(self) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT id, title, length(content), created_at, updated_at "
                "FROM knowledge_documents ORDER BY updated_at DESC, id"
            ).fetchall()
        return [
            dict(zip(
                ("id", "title", "content_chars", "created_at", "updated_at"),
                row, strict=True,
            ))
            for row in rows
        ]

    def delete(self, document_id: str) -> None:
        if not isinstance(document_id, str) or not re.fullmatch(r"[a-f0-9]{32}", document_id):
            raise ValueError("document_id is invalid")
        with closing(self._connect()) as db, db:
            cursor = db.execute("DELETE FROM knowledge_documents WHERE id = ?", (document_id,))
            if cursor.rowcount != 1:
                raise KeyError(document_id)

    def search(self, query: str, limit: int = 5) -> list[dict]:
        query = self._text(query, "query", _MAX_QUERY_CHARS)
        if type(limit) is not int or not 1 <= limit <= _MAX_RESULTS:
            raise ValueError(f"limit must be between 1 and {_MAX_RESULTS}")
        terms = _TOKEN.findall(query)
        if not terms:
            raise ValueError("query must contain at least one searchable term")
        # FTS5 unicode61 splits hyphens into separate terms; avoid broadening a query.
        if any("-" in term for term in terms):
            return []
        # Build a quoted AND query; user input is never interpreted as FTS syntax.
        expression = " AND ".join('"' + term.replace('"', '""') + '"' for term in terms[:20])
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT d.id, d.title, snippet(knowledge_fts, 2, '[', ']', ' … ', 18), "
                "bm25(knowledge_fts) "
                "FROM knowledge_fts JOIN knowledge_documents d ON d.id = knowledge_fts.document_id "
                "WHERE knowledge_fts MATCH ? ORDER BY bm25(knowledge_fts), d.updated_at DESC "
                "LIMIT ?",
                (expression, limit),
            ).fetchall()
        return [
            {"source_id": row[0], "title": row[1], "excerpt": row[2]}
            for row in rows
        ]
