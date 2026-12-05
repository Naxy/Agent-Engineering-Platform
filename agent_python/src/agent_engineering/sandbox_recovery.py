"""Recover abandoned local Docker sandboxes using OS-owned execution locks."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from agent_engineering.container_validation import ATTEMPT_LABEL, ENGINE_HOST, SCOPE_LABEL
from agent_engineering.sandbox_lifecycle import SandboxLifecycle
from agent_engineering.validation import ValidationError, ValidationRunner

_ATTEMPT = re.compile(r"[a-f0-9]{32}")
_CONTAINER = re.compile(r"[a-f0-9]{64}")
_NAME = re.compile(r"aep-validation-[a-f0-9]{32}")


class SandboxRecovery:
    """Coordinate owners and reapers sharing a trusted local state directory."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory).resolve(strict=True)
        if not self.directory.is_dir():
            raise ValueError("sandbox recovery location must be a directory")
        path = os.path.normcase(str(self.directory))
        self.scope = hashlib.sha256(os.fsencode(path)).hexdigest()
        self.instance_id = uuid4().hex

    @contextmanager
    def owner_lock(self, attempt: str) -> Iterator[bool]:
        if _ATTEMPT.fullmatch(attempt) is None:
            raise ValueError("invalid sandbox attempt identifier")
        # Stripes are retained to prevent unlink/reopen races on POSIX. A collision
        # skips recovery or declines a launch until the current owner releases it.
        path = self.directory / f"owner-{attempt[:3]}.lock"
        with path.open("a+b") as handle:
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, PermissionError):
                yield False
            except OSError as exc:
                if os.name != "nt" or exc.errno != 13:
                    raise
                yield False
            else:
                yield True

    def reap(self, docker_executable: str) -> dict[str, int]:
        """Remove abandoned containers in this scope and persist recovery events."""
        if not os.path.isabs(docker_executable):
            raise ValueError("docker executable must be an absolute path")
        lifecycle = SandboxLifecycle(self.directory, self.scope)
        lifecycle.heartbeat(self.instance_id)
        try:
            counts = self._reap(docker_executable, lifecycle)
        except BaseException:
            lifecycle.heartbeat(self.instance_id, finished=True, failed=True)
            raise
        lifecycle.heartbeat(self.instance_id, finished=True, failed=bool(counts["failed"]))
        return counts

    def _reap(self, docker_executable: str, lifecycle: SandboxLifecycle) -> dict[str, int]:
        counts = {"removed": 0, "active": 0, "failed": 0}
        with TemporaryDirectory(prefix="aep-recovery-") as temporary:
            config = Path(temporary)
            prefix = (docker_executable, "--host", ENGINE_HOST, "--config", str(config))
            environment = ValidationRunner._build_environment({})

            def execute(*args: str):
                return ValidationRunner._execute(
                    "sandbox-recovery", (*prefix, *args), environment, config, 5.0, 1024 * 1024
                )

            listed = execute(
                "container", "ls", "--all", "--no-trunc",
                "--filter", "label=aep.validation=true",
                "--filter", f"label={SCOPE_LABEL}={self.scope}",
                "--format", '{{.ID}} {{.Names}} {{.Label "aep.validation.attempt"}}',
            )
            if listed.status != "passed" or listed.stdout_truncated:
                raise ValidationError("could not obtain a bounded list of sandbox containers")
            candidates = []
            for line in listed.stdout.splitlines():
                fields = line.split()
                if len(fields) != 3 or not all(
                    pattern.fullmatch(value)
                    for pattern, value in zip((_CONTAINER, _NAME, _ATTEMPT), fields, strict=True)
                ):
                    raise ValidationError("malformed sandbox container listing")
                candidates.append(fields)
            with closing(sqlite3.connect(self.directory / "audit.sqlite", timeout=5)) as audit:
                audit.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sandbox_recovery_audit (
                        sequence INTEGER PRIMARY KEY, container_id TEXT NOT NULL,
                        container_name TEXT NOT NULL, attempt TEXT NOT NULL,
                        action TEXT NOT NULL, observed_at REAL NOT NULL
                    )
                    """
                )
                for container_id, name, attempt in candidates:
                    with self.owner_lock(attempt) as acquired:
                        if not acquired:
                            counts["active"] += 1
                            continue
                        current = execute(
                            "container", "ls", "--all", "--no-trunc", "--quiet",
                            "--filter", f"id={container_id}",
                            "--filter", f"label={SCOPE_LABEL}={self.scope}",
                            "--filter", f"label={ATTEMPT_LABEL}={attempt}",
                        )
                        if current.status != "passed" or current.stdout_truncated:
                            counts["failed"] += 1
                            continue
                        if not current.stdout.strip():
                            continue
                        if current.stdout.strip() != container_id:
                            raise ValidationError("sandbox identity changed before recovery")
                        self._record(audit, container_id, name, attempt, "started")
                        result = execute("container", "rm", "--force", container_id)
                        outcome = "removed" if result.status == "passed" else "failed"
                        self._record(audit, container_id, name, attempt, outcome)
                        counts[outcome] += 1
            for attempt in lifecycle.pending():
                with self.owner_lock(attempt) as acquired:
                    if not acquired:
                        continue
                    remaining = execute(
                        "container", "ls", "--all", "--quiet",
                        "--filter", f"label={SCOPE_LABEL}={self.scope}",
                        "--filter", f"label={ATTEMPT_LABEL}={attempt}",
                    )
                    if remaining.status != "passed" or remaining.stdout_truncated:
                        counts["failed"] += 1
                    elif not remaining.stdout.strip():
                        try:
                            lifecycle.cleanup(attempt)
                        except (ValidationError, OSError, sqlite3.Error):
                            lifecycle.transition(attempt, "needs_reconciliation")
                            counts["failed"] += 1
        return counts

    @staticmethod
    def _record(
        database: sqlite3.Connection, container_id: str, name: str, attempt: str, action: str
    ) -> None:
        with database:
            database.execute(
                """
                INSERT INTO sandbox_recovery_audit(
                    container_id, container_name, attempt, action, observed_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (container_id, name, attempt, action, time.time()),
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--docker")
    parser.add_argument("--watch", type=float, metavar="SECONDS")
    parser.add_argument("--audit", choices=("summary", "list", "health"))
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--stale-after", type=float, default=60)
    args = parser.parse_args()
    if args.watch is not None and (not math.isfinite(args.watch) or args.watch <= 0):
        parser.error("--watch must be a finite positive interval")
    recovery = SandboxRecovery(args.directory)
    if args.audit:
        if args.docker is not None or args.watch is not None:
            parser.error("--audit is a read-only command")
        journal = SandboxLifecycle(recovery.directory, recovery.scope, initialize=False)
        try:
            result = journal.inspect(
                args.audit, after=args.after, limit=args.limit, stale_after=args.stale_after
            )
        except (ValueError, OSError, sqlite3.Error):
            parser.exit(1, "sandbox audit unavailable\n")
        print(json.dumps(result), flush=True)
        return
    if args.docker is None:
        parser.error("--docker is required for recovery")
    while True:
        try:
            result = recovery.reap(args.docker)
            print(json.dumps(result), flush=True)
        except (ValidationError, OSError, sqlite3.Error) as exc:
            if args.watch is None:
                parser.exit(1, f"{exc}\n")
            print(json.dumps({"error": type(exc).__name__}), flush=True)
        else:
            if args.watch is None:
                raise SystemExit(int(result["failed"] > 0))
        time.sleep(args.watch)


if __name__ == "__main__":
    main()
