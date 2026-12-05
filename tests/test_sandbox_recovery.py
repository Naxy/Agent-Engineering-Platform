import os
import subprocess
import sys
import time
from pathlib import Path

from test_validation import docker_test_settings

from agent_engineering.container_validation import ENGINE_HOST, SCOPE_LABEL
from agent_engineering.sandbox_recovery import SandboxRecovery


def test_recovery_lock_excludes_other_owners_in_same_scope(tmp_path):
    recovery = SandboxRecovery(tmp_path)
    other = SandboxRecovery(tmp_path)
    attempt = "a" * 32
    assert other.scope == recovery.scope
    with recovery.owner_lock(attempt) as acquired:
        assert acquired
        with other.owner_lock(attempt) as available:
            assert not available
    with other.owner_lock(attempt) as acquired:
        assert acquired


def test_recovers_running_container_after_real_host_process_crash(tmp_path):
    docker, image = docker_test_settings()
    recovery = SandboxRecovery(tmp_path)
    script = tmp_path / "start.py"
    script.write_text(
        """
import sys
from pathlib import Path
from agent_engineering import (
    ContainerValidationPolicy, LocalRepositoryWorkspace, ValidationPolicy, ValidationProfile,
    ValidationRunner,
)
from agent_engineering.container_validation import run_container_validation

root, docker, image = sys.argv[1:]
policy = ContainerValidationPolicy(docker, image, recovery_directory=root)
profile = ValidationProfile("crash_test", "/bin/sh", ("-c", "sleep 90"), sandbox=policy)
runner = ValidationRunner(LocalRepositoryWorkspace(Path(root)), ValidationPolicy(()))
run_container_validation(runner, profile, policy, 70, 1024, None)
""",
        encoding="utf-8",
    )
    source = Path(__file__).resolve().parents[1] / "agent_python" / "src"
    with subprocess.Popen(
        [sys.executable, str(script), str(tmp_path), docker, image],
        env={**os.environ, "PYTHONPATH": str(source), "TEMP": str(tmp_path),
             "TMP": str(tmp_path), "TMPDIR": str(tmp_path)},
    ) as worker:
        try:
            deadline = time.monotonic() + 15
            while True:
                running = subprocess.run(
                    [docker, "--host", ENGINE_HOST, "ps", "--quiet", "--no-trunc",
                     "--filter", f"label={SCOPE_LABEL}={recovery.scope}"],
                    check=True, capture_output=True, text=True, timeout=5,
                ).stdout.strip()
                if running:
                    break
                assert worker.poll() is None and time.monotonic() < deadline
                time.sleep(0.1)
            assert recovery.reap(docker) == {"removed": 0, "active": 1, "failed": 0}
            other_directory = tmp_path / "other"
            other_directory.mkdir()
            assert SandboxRecovery(other_directory).reap(docker) == {
                "removed": 0, "active": 0, "failed": 0,
            }
            worker.kill()
            worker.wait(timeout=5)
            assert recovery.reap(docker) == {"removed": 1, "active": 0, "failed": 0}
            assert recovery.reap(docker) == {"removed": 0, "active": 0, "failed": 0}
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=5)
            recovery.reap(docker)
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(tmp_path / "audit.sqlite")) as audit:
        rows = audit.execute(
            "SELECT container_id, action FROM sandbox_recovery_audit ORDER BY sequence"
        ).fetchall()
    assert rows == [(running, "started"), (running, "removed")]
