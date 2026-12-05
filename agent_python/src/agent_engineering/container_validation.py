"""Run a validation profile in a local Docker Linux sandbox."""

from __future__ import annotations

import os
import re
import sqlite3
import stat
import time
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from agent_engineering.repository_workspace import WorkspaceError
from agent_engineering.validation import (
    ContainerValidationPolicy,
    ValidationError,
    ValidationProfile,
    ValidationResult,
    ValidationRunner,
)

_ENGINE_INFO = "{{.OSType}} {{.MemoryLimit}} {{.SwapLimit}} {{.CPUCfsQuota}} {{.PidsLimit}}"
_CLEANUP_TIMEOUT = 5.0
_CONTAINER_ID = re.compile(r"[a-f0-9]{64}")
TOOL_ARGUMENTS_FILE = ".aep-tool-arguments.json"
ENGINE_HOST = (
    "npipe:////./pipe/dockerDesktopLinuxEngine"
    if os.name == "nt" else "unix:///var/run/docker.sock"
)
SCOPE_LABEL = "aep.validation.recovery"
ATTEMPT_LABEL = "aep.validation.attempt"


def new_container_name() -> str:
    return f"aep-validation-{uuid4().hex}"


def run_container_validation(
    runner: ValidationRunner,
    profile: ValidationProfile,
    policy: ContainerValidationPolicy,
    timeout: float,
    output_limit: int,
    name: str | None,
    *,
    tool_arguments: bytes | None = None,
    execution_id: str | None = None,
    operation_id: str | None = None,
) -> ValidationResult:
    name = new_container_name() if name is None else name
    if not re.fullmatch(r"aep-validation-[a-f0-9]{32}", name):
        raise ValidationError("invalid sandbox container identifier")

    started = time.monotonic()
    command = (profile.executable, *profile.args)

    def failure(message: str, *, timed_out: bool = False) -> ValidationResult:
        return ValidationResult(
            profile.name, "timed_out" if timed_out else "failed", None,
            time.monotonic() - started, "", message[:output_limit],
            False, len(message) > output_limit, command,
        )

    with ExitStack() as ownership:
        attempt = uuid4().hex
        owner_label = f"{ATTEMPT_LABEL}={attempt}"
        labels = ("--label", "aep.validation=true", "--label", owner_label)
        lifecycle = None
        cleanup_allowed = True
        if policy.recovery_directory is None:
            root = Path(ownership.enter_context(TemporaryDirectory(prefix="aep-validation-")))
        else:
            from agent_engineering.sandbox_lifecycle import SandboxLifecycle
            from agent_engineering.sandbox_recovery import SandboxRecovery

            try:
                recovery = SandboxRecovery(policy.recovery_directory)
                if not ownership.enter_context(recovery.owner_lock(attempt)):
                    return failure("sandbox recovery ownership unavailable")
                lifecycle = SandboxLifecycle(recovery.directory, recovery.scope)
                root = lifecycle.register(
                    attempt, name, time.time() + timeout, execution_id, operation_id
                )
            except (OSError, ValueError, sqlite3.Error, ValidationError):
                return failure("sandbox execution registration unavailable")
            labels += ("--label", f"{SCOPE_LABEL}={recovery.scope}")

            def cleanup_staging() -> None:
                if cleanup_allowed:
                    lifecycle.cleanup(attempt)

            ownership.callback(cleanup_staging)
        snapshot = root / "workspace"
        snapshot.mkdir(mode=0o755)
        config = root / "docker-config"
        config.mkdir()
        try:
            _stage_workspace(runner, policy, snapshot, tool_arguments)
        except (WorkspaceError, OSError, ValidationError):
            return failure("sandbox workspace snapshot rejected")
        if any(character in str(snapshot) for character in (',', '"', '\r', '\n')):
            return failure("sandbox temporary path is incompatible with Docker mount syntax")

        docker = (policy.docker_executable, "--host", ENGINE_HOST, "--config", str(config))
        environment = runner._build_environment({})

        def execute(*args: str, limit: int = 4096, cleanup: bool = False) -> ValidationResult:
            remaining = _CLEANUP_TIMEOUT if cleanup else started + timeout - time.monotonic()
            if remaining <= 0:
                return failure("sandbox validation deadline exceeded", timed_out=True)
            return runner._execute(profile.name, (*docker, *args), environment,
                                   root, remaining, limit)

        info = execute("info", "--format", _ENGINE_INFO)
        if info.status != "passed" or info.stdout.strip() != "linux true true true true":
            return failure("local Linux Docker engine with resource limits unavailable",
                           timed_out=info.status == "timed_out")
        image = execute(
            "image", "inspect", "--format", '{{.Os}} {{json (index .Config "Volumes")}}',
            policy.image,
        )
        if image.status != "passed" or image.stdout.strip() not in {"linux null", "linux {}"}:
            return failure("pinned Linux image unavailable or declares writable volumes",
                           timed_out=image.status == "timed_out")

        container_id = None
        try:
            cleanup_allowed = False
            result = execute(
                "container", "create", "--name", name,
                *labels,
                "--pull=never", "--read-only",
                "--network=none", "--ipc=none", "--cap-drop=ALL", "--user=65534:65534",
                "--security-opt=no-new-privileges=true", "--security-opt=seccomp=builtin",
                "--memory", f"{policy.memory_mib}m", "--memory-swap", f"{policy.memory_mib}m",
                "--cpus", str(policy.cpu_cores), "--pids-limit", str(policy.max_processes),
                "--ulimit=core=0:0", "--no-healthcheck", "--log-driver=none",
                "--mount", f"type=bind,source={snapshot},target=/workspace,readonly,"
                "bind-recursive=disabled",
                "--tmpfs", f"/tmp:rw,nosuid,nodev,noexec,size={policy.scratch_mib}m",
                "--env=HOME=/tmp", "--env=TMPDIR=/tmp", "--workdir=/workspace",
                "--entrypoint", profile.executable, policy.image, *profile.args,
            )
            candidate = result.stdout.strip()
            if result.status != "passed" or _CONTAINER_ID.fullmatch(candidate) is None:
                # A failed response may have left an inert container. Only remove a
                # container bearing this attempt's label, never an arbitrary name match.
                owned = execute(
                    "container", "ls", "--all", "--quiet", "--no-trunc",
                    "--filter", f"label={owner_label}", cleanup=True,
                )
                if owned.status != "passed":
                    raise ValidationError(f"sandbox cleanup unconfirmed for {name}")
                candidate = owned.stdout.strip()
                if candidate:
                    if _CONTAINER_ID.fullmatch(candidate) is None:
                        raise ValidationError(f"sandbox container identity unconfirmed for {name}")
                    container_id = candidate
                else:
                    cleanup_allowed = True
                return failure("sandbox container could not be created",
                               timed_out=result.status == "timed_out")
            container_id = candidate
            if lifecycle is not None:
                lifecycle.transition(attempt, "created", container_id=container_id)
                lifecycle.transition(attempt, "running")
            result = execute("container", "start", "--attach", container_id, limit=output_limit)
            return replace(result, duration_seconds=time.monotonic() - started, command=command)
        finally:
            if container_id is not None:
                removed = execute("container", "rm", "--force", container_id, cleanup=True)
                if removed.status != "passed":
                    raise ValidationError(f"sandbox cleanup unconfirmed for {name}")
                cleanup_allowed = True


def _stage_workspace(
    runner: ValidationRunner,
    policy: ContainerValidationPolicy,
    destination: Path,
    tool_arguments: bytes | None,
) -> None:
    if len(policy.workspace_files) > runner.workspace.policy.max_list_entries:
        raise ValidationError("sandbox snapshot exceeds workspace file count")
    remaining = policy.max_snapshot_bytes
    if tool_arguments is not None:
        remaining -= len(tool_arguments)
        if remaining < 0:
            raise ValidationError("sandbox tool input exceeds snapshot byte limit")
        arguments_file = destination / TOOL_ARGUMENTS_FILE
        arguments_file.write_bytes(tool_arguments)
        arguments_file.chmod(0o644)
    for name in policy.workspace_files:
        source = runner.workspace._resolve(name)
        source_stat = source.stat()
        if not stat.S_ISREG(source_stat.st_mode) or source_stat.st_nlink != 1:
            raise ValidationError("sandbox snapshot requires an unlinked regular file")
        limit = min(remaining, runner.workspace.policy.max_file_bytes)
        if source_stat.st_size > limit:
            raise ValidationError("sandbox snapshot exceeds byte limit")
        with source.open("rb") as handle:
            opened = os.fstat(handle.fileno())
            if not os.path.samestat(source_stat, opened) or opened.st_nlink != 1:
                raise ValidationError("sandbox snapshot source changed before reading")
            content = handle.read(limit + 1)
        if len(content) > limit:
            raise ValidationError("sandbox snapshot exceeds byte limit")
        remaining -= len(content)
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as handle:
            handle.write(content)
        target.chmod(0o644)
