"""Offline, integrity-checked backup and restore for the complete Agent Console data directory."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _integrity_check(connection: sqlite3.Connection, path: Path) -> None:
    result = connection.execute("PRAGMA integrity_check").fetchone()
    if result is None or result[0] != "ok":
        raise RuntimeError(f"SQLite integrity check failed: {path.name}")


def backup_agent_console_data(source_directory: str | Path, backup_directory: str | Path) -> dict:
    """Create an offline SQLite-consistent snapshot of every Console database.

    Stop the Agent Console before calling this function so the multi-database
    snapshot represents one application state. Non-SQLite files and credentials
    are intentionally excluded.
    """
    source = Path(source_directory).resolve()
    destination = Path(backup_directory).resolve()
    if not source.is_dir():
        raise ValueError("Agent Console data directory does not exist")
    if destination.exists():
        raise FileExistsError("backup destination already exists")
    if destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError("backup destination and source must not contain each other")

    files = sorted(source.glob("*.sqlite"))
    if not files:
        raise ValueError("Agent Console data directory contains no SQLite databases")

    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir(parents=False, exist_ok=False)
    created = True
    entries = []
    try:
        for source_file in files:
            if source_file.is_symlink() or not source_file.is_file():
                raise ValueError("SQLite database paths must be regular files")
            target_file = destination / source_file.name
            with closing(sqlite3.connect(
                f"{source_file.as_uri()}?mode=ro", uri=True, timeout=10,
            )) as source_db, closing(sqlite3.connect(target_file, timeout=10)) as target_db:
                _integrity_check(source_db, source_file)
                source_db.backup(target_db)
                _integrity_check(target_db, target_file)
            entries.append({
                "name": source_file.name,
                "bytes": target_file.stat().st_size,
                "sha256": _sha256(target_file),
            })

        manifest = {
            "version": 1,
            "created_at": datetime.now(UTC).isoformat(),
            "source_directory": source.name,
            "files": entries,
        }
        manifest_path = destination / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )
        return {
            "status": "backed_up",
            "database_count": len(entries),
            "manifest_sha256": _sha256(manifest_path),
            "files": entries,
        }
    except Exception:
        if created and destination.exists():
            shutil.rmtree(destination)
        raise


def restore_agent_console_backup(
    backup_directory: str | Path, target_directory: str | Path,
) -> dict:
    """Restore a verified backup into a new data directory without overwriting files."""
    backup = Path(backup_directory).resolve()
    target = Path(target_directory).resolve()
    manifest_path = backup / "manifest.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        raise ValueError("backup manifest is missing or unsafe")
    if target.exists():
        raise FileExistsError("restore target already exists")
    if target.is_relative_to(backup) or backup.is_relative_to(target):
        raise ValueError("restore target and backup must not contain each other")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("backup manifest is invalid") from error
    if (
        not isinstance(manifest, dict)
        or manifest.get("version") != 1
        or not isinstance(manifest.get("files"), list)
        or not manifest["files"]
    ):
        raise ValueError("unsupported or empty Agent Console backup manifest")

    names: set[str] = set()
    for entry in manifest["files"]:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("name"), str)
            or Path(entry["name"]).name != entry["name"]
            or not entry["name"].endswith(".sqlite")
            or entry["name"] in names
            or not isinstance(entry.get("bytes"), int)
            or entry["bytes"] < 0
            or not isinstance(entry.get("sha256"), str)
            or len(entry["sha256"]) != 64
        ):
            raise ValueError("backup manifest contains an unsafe database entry")
        names.add(entry["name"])

    target.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir(parents=False, exist_ok=False)
    try:
        restored = []
        for entry in manifest["files"]:
            source_file = backup / entry["name"]
            target_file = target / entry["name"]
            if (
                source_file.is_symlink()
                or not source_file.is_file()
                or source_file.stat().st_size != entry["bytes"]
                or _sha256(source_file) != entry["sha256"]
            ):
                raise ValueError(f"backup database failed integrity verification: {entry['name']}")
            with closing(sqlite3.connect(
                f"{source_file.as_uri()}?mode=ro", uri=True, timeout=10,
            )) as source_db, closing(sqlite3.connect(target_file, timeout=10)) as target_db:
                _integrity_check(source_db, source_file)
                source_db.backup(target_db)
                _integrity_check(target_db, target_file)
            restored.append(entry["name"])

        return {
            "status": "restored",
            "database_count": len(restored),
            "manifest_sha256": _sha256(manifest_path),
            "files": restored,
        }
    except Exception:
        shutil.rmtree(target)
        raise
