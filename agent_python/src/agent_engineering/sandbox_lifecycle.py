"""Persistent metadata and safe removal for Docker sandbox input directories."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import stat
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from agent_engineering.validation import ValidationError

_ATTEMPT = re.compile(r"[a-f0-9]{32}")


def _regular_directory(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValidationError("sandbox staging path is not a plain directory")
    return info


def _identity(info: os.stat_result) -> tuple[str, str]:
    return str(info.st_dev), str(info.st_ino)


class SandboxLifecycle:
    """One trusted scope's durable sandbox journal and staging registry."""

    def __init__(self, directory: Path, scope: str, *, initialize: bool = True) -> None:
        self.directory = directory
        self.scope = scope
        self.database = directory / "audit.sqlite"
        self.staging = directory / "managed-inputs"
        if not initialize:
            return
        self.staging.mkdir(mode=0o700, exist_ok=True)
        _regular_directory(self.staging)
        with self._connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sandbox_attempts (
                    scope TEXT NOT NULL, attempt_id TEXT NOT NULL, name TEXT NOT NULL,
                    execution_id TEXT, operation_id TEXT, container_id TEXT,
                    status TEXT NOT NULL, staging_id TEXT NOT NULL,
                    device TEXT NOT NULL, inode TEXT NOT NULL,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    deadline_at REAL NOT NULL, version INTEGER NOT NULL,
                    PRIMARY KEY (scope, attempt_id)
                );
                CREATE INDEX IF NOT EXISTS sandbox_pending_attempts
                    ON sandbox_attempts(scope, status);
                CREATE TABLE IF NOT EXISTS sandbox_lifecycle_events (
                    sequence INTEGER PRIMARY KEY, scope TEXT NOT NULL, attempt_id TEXT NOT NULL,
                    action TEXT NOT NULL, observed_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sandbox_events_scope_sequence
                    ON sandbox_lifecycle_events(scope, sequence);
                CREATE TABLE IF NOT EXISTS sandbox_reaper_heartbeat (
                    scope TEXT NOT NULL, instance_id TEXT NOT NULL,
                    last_scan_at REAL NOT NULL, last_success_at REAL,
                    failure_count INTEGER NOT NULL,
                    PRIMARY KEY (scope, instance_id)
                );
                """
            )

    @contextmanager
    def _connection(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        target = self.database.as_uri() + "?mode=ro" if readonly else str(self.database)
        with closing(sqlite3.connect(target, uri=readonly, timeout=5)) as conn, conn:
            conn.row_factory = sqlite3.Row
            yield conn

    def register(
        self, attempt: str, name: str, deadline_at: float,
        execution_id: str | None, operation_id: str | None,
    ) -> Path:
        if _ATTEMPT.fullmatch(attempt) is None:
            raise ValidationError("invalid sandbox attempt identifier")
        _regular_directory(self.staging)
        path = self.staging / attempt
        path.mkdir(mode=0o700)
        device, inode = _identity(_regular_directory(path))
        now = time.time()
        try:
            with self._connection() as conn:
                conn.execute(
                    """
                    INSERT INTO sandbox_attempts VALUES (
                        ?, ?, ?, ?, ?, NULL, 'registered', ?, ?, ?, ?, ?, ?, 1
                    )
                    """,
                    (self.scope, attempt, name, execution_id, operation_id, attempt,
                     device, inode, now, now, deadline_at),
                )
                self._event(conn, attempt, "registered", now)
        except sqlite3.Error:
            path.rmdir()
            raise
        return path

    def transition(self, attempt: str, state: str, *, container_id: str | None = None) -> None:
        now = time.time()
        with self._connection() as conn:
            changed = conn.execute(
                """
                UPDATE sandbox_attempts
                SET status = ?, updated_at = ?, version = version + 1,
                    container_id = COALESCE(?, container_id)
                WHERE scope = ? AND attempt_id = ? AND status != 'cleaned'
                """,
                (state, now, container_id, self.scope, attempt),
            ).rowcount
            if changed != 1:
                raise ValidationError("sandbox attempt is absent or already cleaned")
            self._event(conn, attempt, state, now)

    def _event(self, conn: sqlite3.Connection, attempt: str, action: str, now: float) -> None:
        conn.execute(
            """
            INSERT INTO sandbox_lifecycle_events(scope, attempt_id, action, observed_at)
            VALUES (?, ?, ?, ?)
            """,
            (self.scope, attempt, action, now),
        )

    def pending(self) -> tuple[str, ...]:
        with self._connection(readonly=True) as conn:
            return tuple(row[0] for row in conn.execute(
                "SELECT attempt_id FROM sandbox_attempts WHERE scope = ? AND status != 'cleaned'",
                (self.scope,),
            ))

    def cleanup(self, attempt: str) -> None:
        """Remove only the registered directory, after the caller establishes quiescence."""
        with self._connection(readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM sandbox_attempts WHERE scope = ? AND attempt_id = ?",
                (self.scope, attempt),
            ).fetchone()
        if row is None or row["status"] == "cleaned":
            return
        if _ATTEMPT.fullmatch(attempt) is None or row["staging_id"] != attempt:
            raise ValidationError("invalid registered staging directory")
        self.transition(attempt, "cleanup_requested")
        _regular_directory(self.staging)
        original = self.staging / attempt
        retired = self.staging / (attempt + ".retired")
        expected = (row["device"], row["inode"])
        if os.path.lexists(original):
            if os.path.lexists(retired) or _identity(_regular_directory(original)) != expected:
                raise ValidationError("sandbox staging directory identity has changed")
            original.rename(retired)
        if os.path.lexists(retired):
            if _identity(_regular_directory(retired)) != expected:
                raise ValidationError("retired sandbox staging identity has changed")
            if retired.resolve(strict=True) != retired or retired.parent != self.staging:
                raise ValidationError("retired sandbox staging resolved outside the registry")
            for folder, dirs, files in os.walk(retired, followlinks=False):
                for name in (*dirs, *files):
                    info = (Path(folder) / name).lstat()
                    if stat.S_ISLNK(info.st_mode) or (
                        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    ):
                        raise ValidationError("sandbox staging contains a link or reparse point")
            if _identity(_regular_directory(retired)) != expected:
                raise ValidationError("retired sandbox staging identity has changed")
            shutil.rmtree(retired)
        self.transition(attempt, "cleaned")

    def heartbeat(self, instance: str, *, finished: bool = False, failed: bool = False) -> None:
        now = time.time()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO sandbox_reaper_heartbeat VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(scope, instance_id) DO UPDATE SET
                    last_scan_at = CASE WHEN ? THEN last_scan_at ELSE excluded.last_scan_at END,
                    last_success_at = COALESCE(excluded.last_success_at, last_success_at),
                    failure_count = failure_count + excluded.failure_count
                """,
                (self.scope, instance, now, now if finished and not failed else None,
                 int(failed), finished),
            )

    def inspect(
        self, mode: str, *, after: int = 0, limit: int = 50, stale_after: float = 60
    ) -> dict[str, Any]:
        if after < 0 or not 1 <= limit <= 200 or not 0 < stale_after < float("inf"):
            raise ValueError("invalid audit cursor or limit")
        with self._connection(readonly=True) as conn:
            conn.execute("BEGIN")
            if mode == "list":
                rows = conn.execute(
                    """
                    SELECT sequence, attempt_id, action, observed_at
                    FROM sandbox_lifecycle_events
                    WHERE scope = ? AND sequence > ? ORDER BY sequence LIMIT ?
                    """,
                    (self.scope, after, limit),
                )
                events = [dict(row) for row in rows]
                return {"events": events, "after": events[-1]["sequence"] if events else after}
            pending = conn.execute(
                "SELECT count(*) FROM sandbox_attempts WHERE scope = ? AND status != 'cleaned'",
                (self.scope,),
            ).fetchone()[0]
            if mode == "health":
                rows = conn.execute(
                    """
                    SELECT instance_id, last_scan_at, last_success_at, failure_count
                    FROM sandbox_reaper_heartbeat WHERE scope = ?
                    ORDER BY last_scan_at DESC LIMIT ?
                    """,
                    (self.scope, limit),
                )
                cutoff = time.time() - stale_after
                reapers = []
                for row in rows:
                    last_success = row["last_success_at"]
                    reapers.append({
                        **dict(row), "stale": last_success is None or last_success < cutoff
                    })
                return {"unresolved": pending, "reapers": reapers}
            totals = conn.execute(
                "SELECT status, count(*) FROM sandbox_attempts WHERE scope = ? GROUP BY status",
                (self.scope,),
            )
            return {"unresolved": pending, "states": dict(totals)}
