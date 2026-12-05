"""Create verified SQLite copies of a Coding Agent database."""

from __future__ import annotations

import math
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

_REQUIRED_TABLES = {
    "coding_runs", "coding_operations", "agent_run_queue", "worker_leases",
    "task_plans", "task_leases", "task_lease_fences",
}


def backup_coding_database(
    source: str | Path, destination: str | Path, *, timeout_seconds: float = 30,
) -> Path:
    """Publish a verified, standalone copy at a path that does not already exist."""
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be finite and positive")
    source_path = Path(source).resolve(strict=True)
    # Resolve the directory without following an existing destination symlink.
    requested = Path(destination)
    target = requested.parent.resolve(strict=True) / requested.name
    if os.path.lexists(target):
        raise FileExistsError(target)
    deadline = time.monotonic() + timeout_seconds

    def ensure_time() -> None:
        if time.monotonic() >= deadline:
            raise TimeoutError("SQLite backup exceeded its deadline")

    def progress(status: int, remaining: int, total: int) -> None:
        ensure_time()

    def interrupt_check() -> int:
        return int(time.monotonic() >= deadline)

    with TemporaryDirectory(prefix=".coding-backup-", dir=target.parent) as temporary:
        staging = Path(temporary) / "snapshot.sqlite"
        os.close(os.open(staging, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
        with (
            closing(sqlite3.connect(
                f"{source_path.as_uri()}?mode=ro", uri=True, timeout=0.25,
            )) as reader,
            closing(sqlite3.connect(staging, timeout=0.25)) as writer,
        ):
            reader.backup(writer, pages=128, progress=progress, sleep=0.05)
            writer.set_progress_handler(interrupt_check, 1_000)
            mode = writer.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
            if mode != "delete":
                raise sqlite3.DatabaseError("Unable to create a standalone SQLite snapshot")
            tables = {
                row[0] for row in writer.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if not _REQUIRED_TABLES <= tables:
                raise ValueError("source does not contain a complete Coding Agent database")
            try:
                verified = writer.execute("PRAGMA quick_check").fetchall()
            except sqlite3.OperationalError:
                ensure_time()
                raise
            if verified != [("ok",)]:
                raise sqlite3.DatabaseError("SQLite snapshot failed its integrity check")
        ensure_time()
        # Publish without replacing existing paths, even if another writer wins the race.
        os.link(staging, target)
    return target
