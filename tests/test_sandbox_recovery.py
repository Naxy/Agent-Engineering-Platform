import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_validation import docker_test_settings

from agent_engineering.container_validation import ENGINE_HOST, SCOPE_LABEL
from agent_engineering.sandbox_lifecycle import SandboxLifecycle
from agent_engineering.sandbox_recovery import SandboxRecovery
from agent_engineering.validation import ContainerValidationPolicy, ValidationError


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
            journal = SandboxLifecycle(recovery.directory, recovery.scope)
            abandoned_input = journal.register(
                "c" * 32, "pre-create-crash", time.time() + 10, None, None,
            )
            assert recovery.reap(docker) == {"removed": 0, "active": 1, "failed": 0}
            assert not abandoned_input.exists()
            other_directory = tmp_path / "other"
            other_directory.mkdir()
            assert SandboxRecovery(other_directory).reap(docker) == {
                "removed": 0, "active": 0, "failed": 0,
            }
            worker.kill()
            worker.wait(timeout=5)
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(
                    lambda reaper: reaper.reap(docker), (recovery, SandboxRecovery(tmp_path))
                ))
            assert sum(result["removed"] for result in results) == 1
            assert sum(result["failed"] for result in results) == 0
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
    journal = SandboxLifecycle(recovery.directory, recovery.scope, initialize=False)
    assert journal.inspect("summary") == {"unresolved": 0, "states": {"cleaned": 2}}


@pytest.mark.parametrize(("boundary", "removed"), [
    ("before_create", 0), ("after_create", 1), ("after_remove", 0),
])
def test_recovers_registered_staging_across_real_docker_crash_windows(tmp_path, boundary, removed):
    docker, image = docker_test_settings()
    recovery = SandboxRecovery(tmp_path)
    script = tmp_path / "crash.py"
    script.write_text(
        """
import os
import sys
from agent_engineering import (
    ContainerValidationPolicy, LocalRepositoryWorkspace, ValidationPolicy, ValidationProfile,
    ValidationRunner,
)
from agent_engineering.container_validation import run_container_validation

root, docker, image, boundary = sys.argv[1:]
policy = ContainerValidationPolicy(docker, image, recovery_directory=root)
profile = ValidationProfile("test", "/bin/true", sandbox=policy)
runner = ValidationRunner(LocalRepositoryWorkspace(root), ValidationPolicy(()))
original = runner._execute
def inject(profile, command, environment, cwd, timeout, limit):
    action = " ".join(command[5:7])
    if boundary == "before_create" and action == "container create":
        os._exit(71)
    result = original(profile, command, environment, cwd, timeout, limit)
    if result.status == "passed" and (
        (boundary == "after_create" and action == "container create")
        or (boundary == "after_remove" and action == "container rm")
    ):
        os._exit(71)
    return result
runner._execute = inject
run_container_validation(
    runner, profile, policy, 25, 1024, None, execution_id="run", operation_id="call",
)
""",
        encoding="utf-8",
    )
    source = Path(__file__).resolve().parents[1] / "agent_python" / "src"
    try:
        worker = subprocess.run(
            [sys.executable, str(script), str(tmp_path), docker, image, boundary],
            env={**os.environ, "PYTHONPATH": str(source)}, timeout=30, check=False,
        )
        assert worker.returncode == 71
        journal = SandboxLifecycle(recovery.directory, recovery.scope, initialize=False)
        assert journal.inspect("summary")["unresolved"] == 1
        assert recovery.reap(docker)["removed"] == removed
        assert journal.inspect("summary") == {"unresolved": 0, "states": {"cleaned": 1}}
        assert not list(journal.staging.iterdir())
        assert journal.inspect("health")["reapers"][0]["stale"] is False
        page = journal.inspect("list", limit=1)
        assert page["events"][0]["action"] == "registered"
        assert journal.inspect("list", after=page["after"])["events"][-1]["action"] == "cleaned"
    finally:
        recovery.reap(docker)


def test_replaced_staging_directory_remains_untouched(tmp_path):
    recovery = SandboxRecovery(tmp_path)
    journal = SandboxLifecycle(recovery.directory, recovery.scope)
    attempt = "a" * 32
    path = journal.register(attempt, "test", time.time() + 10, None, None)
    path.rename(tmp_path / "relocated")
    path.mkdir()
    sentinel = path / "keep"
    sentinel.write_text("keep")
    with pytest.raises(ValidationError, match="identity"):
        journal.cleanup(attempt)
    assert sentinel.read_text() == "keep"
    assert journal.inspect("summary")["unresolved"] == 1


def test_cleanup_rejects_nested_windows_junction_or_posix_symlink(tmp_path):
    recovery = SandboxRecovery(tmp_path)
    journal = SandboxLifecycle(recovery.directory, recovery.scope)
    attempt = "b" * 32
    path = journal.register(attempt, "test", time.time() + 10, None, None)
    target = tmp_path / "external"
    target.mkdir()
    sentinel = target / "keep"
    sentinel.write_text("keep")
    link = path / "link"
    if os.name == "nt":
        subprocess.run(
            [shutil.which("pwsh") or "powershell.exe", "-NoProfile", "-Command",
             "New-Item -ItemType Junction -Path $env:AEP_TEST_LINK "
             "-Target $env:AEP_TEST_TARGET | Out-Null"],
            env={**os.environ, "AEP_TEST_LINK": str(link), "AEP_TEST_TARGET": str(target)},
            check=True, timeout=15,
        )
    else:
        link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValidationError, match="link or reparse"):
        journal.cleanup(attempt)
    assert sentinel.read_text() == "keep"
    assert journal.inspect("summary")["unresolved"] == 1


def test_abrupt_reaper_exit_is_visible_and_next_process_can_scan(tmp_path):
    docker, _ = docker_test_settings()
    source = Path(__file__).resolve().parents[1] / "agent_python" / "src"
    script = (
        "import os,sys; from agent_engineering.sandbox_recovery import SandboxRecovery; "
        "r=SandboxRecovery(sys.argv[1]); r._reap=lambda *args: os._exit(72); r.reap(sys.argv[2])"
    )
    crashed = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), docker],
        env={**os.environ, "PYTHONPATH": str(source)}, timeout=10, check=False,
    )
    assert crashed.returncode == 72
    recovery = SandboxRecovery(tmp_path)
    journal = SandboxLifecycle(recovery.directory, recovery.scope, initialize=False)
    assert journal.inspect("health")["reapers"][0]["stale"]
    assert recovery.reap(docker) == {"removed": 0, "active": 0, "failed": 0}
    assert any(not item["stale"] for item in journal.inspect("health")["reapers"])


def test_unwritable_managed_audit_prevents_container_launch(tmp_path, monkeypatch):
    from dataclasses import replace

    from test_validation import isolated_runner, make_runner

    _, proposal, approval, base = make_runner(tmp_path, args=())
    state = tmp_path / "state"
    state.mkdir()
    (state / "audit.sqlite").mkdir()
    runner = isolated_runner(base, docker=sys.executable, image="sha256:" + "a" * 64, args=())
    profile = replace(runner.policy.profiles[0], sandbox=ContainerValidationPolicy(
        sys.executable, "sha256:" + "a" * 64, recovery_directory=str(state),
    ))
    runner.policy = replace(runner.policy, profiles=(profile,))

    def unexpected(*args):
        pytest.fail("the container engine should not be called before recording intent")

    monkeypatch.setattr(runner, "_execute", unexpected)
    outcome = runner.run("pytest", proposal=proposal, approval=approval)
    assert outcome.status == "failed"
    assert "execution registration unavailable" in outcome.stderr
