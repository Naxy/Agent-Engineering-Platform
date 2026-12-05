"""Host-allowlisted, bounded subprocess validation for coding tasks."""

from __future__ import annotations

import math
import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from agent_engineering.coding_plan import CodingPlanProposal, PlanApproval
from agent_engineering.repository_workspace import LocalRepositoryWorkspace


class ValidationError(RuntimeError):
    """Raised when validation cannot be safely configured or authorized."""


@dataclass(frozen=True, slots=True)
class ContainerValidationPolicy:
    """Host-owned, offline sandbox specification for one validation profile."""

    docker_executable: str
    image: str
    workspace_files: tuple[str, ...] = ()
    memory_mib: int = 256
    cpu_cores: float = 1.0
    max_processes: int = 64
    scratch_mib: int = 32
    max_snapshot_bytes: int = 8 * 1024 * 1024
    recovery_directory: str | None = None

    def __post_init__(self) -> None:
        if self.recovery_directory is not None and (
            not isinstance(self.recovery_directory, str)
            or not os.path.isabs(self.recovery_directory)
            or "\x00" in self.recovery_directory
        ):
            raise ValueError("recovery_directory must be an absolute local path")
        if (
            not isinstance(self.docker_executable, str)
            or not os.path.isabs(self.docker_executable)
            or "\x00" in self.docker_executable
        ):
            raise ValueError("docker_executable must be an absolute host path")
        if not isinstance(self.image, str) or not re.fullmatch(
            r"(?:[A-Za-z0-9][A-Za-z0-9./:_-]*@)?sha256:[a-f0-9]{64}", self.image
        ):
            raise ValueError("validation image must be pinned by SHA-256")
        if not isinstance(self.workspace_files, tuple) or any(
            not isinstance(path, str) or not path
            or any(not re.fullmatch(r"[a-zA-Z0-9_.-]+", part) or part in {".", ".."}
                   for part in path.split("/"))
            for path in self.workspace_files
        ):
            raise ValueError("workspace_files must contain portable relative file paths")
        if len({path.casefold() for path in self.workspace_files}) != len(self.workspace_files):
            raise ValueError("workspace_files must be unique")
        if type(self.cpu_cores) not in (int, float) or not 0 < self.cpu_cores <= 64:
            raise ValueError("cpu_cores must be positive and at most 64")
        for name, lower, upper in (
            ("memory_mib", 16, 65536),
            ("max_processes", 1, 4096),
            ("scratch_mib", 1, 4096),
            ("max_snapshot_bytes", 1, 1024 * 1024 * 1024),
        ):
            value = getattr(self, name)
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError(f"{name} must be an integer between {lower} and {upper}")


@dataclass(frozen=True, slots=True)
class ValidationProfile:
    """A host-authored command definition; callers can select only its name."""

    name: str
    executable: str
    args: tuple[str, ...] = ()
    timeout_seconds: float = 120.0
    max_output_bytes: int = 64 * 1024
    environment: tuple[tuple[str, str], ...] = ()
    retry_safe: bool = False
    sandbox: ContainerValidationPolicy | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.retry_safe, bool):
            raise ValueError("retry_safe must be a bool")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("profile name must be non-empty")
        if self.sandbox is not None and not isinstance(self.sandbox, ContainerValidationPolicy):
            raise TypeError("sandbox must be a ContainerValidationPolicy")
        if (
            not isinstance(self.executable, str)
            or not self.executable.strip()
            or "\x00" in self.executable
            or not (
                self.executable.startswith("/") if self.sandbox is not None
                else os.path.isabs(self.executable)
            )
        ):
            raise ValueError("profile executable must be an absolute non-empty path")
        if not isinstance(self.args, tuple) or any(
            not isinstance(item, str) or "\x00" in item for item in self.args
        ):
            raise ValueError("profile args must be an immutable tuple of NUL-free strings")
        if not isinstance(self.environment, tuple):
            raise ValueError("profile environment must be an immutable tuple")
        if any(
            not isinstance(item, tuple) or len(item) != 2
            or not all(isinstance(value, str) for value in item)
            or not item[0] or "=" in item[0] or "\x00" in item[0] or "\x00" in item[1]
            for item in self.environment
        ):
            raise ValueError("environment entries must be valid string key/value pairs")
        if len({key for key, _ in self.environment}) != len(self.environment):
            raise ValueError("environment keys must be unique")
        if self.sandbox is not None and self.environment:
            raise ValueError("sandboxed profiles cannot forward configured environment variables")
        if (
            not isinstance(self.timeout_seconds, (int, float))
            or isinstance(self.timeout_seconds, bool)
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be a finite positive number")
        if not isinstance(self.max_output_bytes, int) or isinstance(
            self.max_output_bytes, bool
        ) or self.max_output_bytes < 1:
            raise ValueError("max_output_bytes must be a positive integer")


@dataclass(frozen=True, slots=True)
class ValidationPolicy:
    """Host-owned execution limits and immutable named profile registry."""

    profiles: tuple[ValidationProfile, ...]
    max_timeout_seconds: float = 300.0
    max_output_bytes: int = 256 * 1024
    require_isolation: bool = False
    _profile_map: Mapping[str, ValidationProfile] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.require_isolation) is not bool:
            raise ValueError("require_isolation must be a bool")
        if not isinstance(self.profiles, tuple):
            raise ValueError("profiles must be an immutable tuple")
        names = [profile.name for profile in self.profiles]
        if len(names) != len(set(names)):
            raise ValueError("validation profile names must be unique")
        if (
            not isinstance(self.max_timeout_seconds, (int, float))
            or isinstance(self.max_timeout_seconds, bool)
            or not math.isfinite(self.max_timeout_seconds)
            or self.max_timeout_seconds <= 0
        ):
            raise ValueError("max_timeout_seconds must be a finite positive number")
        if not isinstance(self.max_output_bytes, int) or isinstance(
            self.max_output_bytes, bool
        ) or self.max_output_bytes < 1:
            raise ValueError("max_output_bytes must be a positive integer")
        object.__setattr__(
            self,
            "_profile_map",
            MappingProxyType({profile.name: profile for profile in self.profiles}),
        )

    @property
    def profile_map(self) -> Mapping[str, ValidationProfile]:
        return self._profile_map


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Observed outcome of one registered validation command."""

    profile_name: str
    status: str
    exit_code: int | None
    duration_seconds: float
    stdout: str
    stderr: str
    stdout_truncated: bool
    stderr_truncated: bool
    command: tuple[str, ...]


class _BoundedCapture:
    """Drain a pipe continuously while retaining no more than the configured bytes."""

    def __init__(self, stream, limit: int) -> None:
        self.stream = stream
        self.limit = limit
        self.data = bytearray()
        self.truncated = False
        self.error: OSError | None = None
        self.thread = threading.Thread(target=self._read, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _read(self) -> None:
        try:
            with self.stream:
                while chunk := self.stream.read1(8192):
                    remaining = self.limit - len(self.data)
                    if remaining > 0:
                        self.data.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        self.truncated = True
        except OSError as exc:
            self.error = exc

    def join(self, deadline: float) -> None:
        self.thread.join(timeout=max(0, deadline - time.monotonic()))
        if self.thread.is_alive():
            raise ValidationError("validation output pipe is still held by a subprocess")
        if self.error is not None:
            raise ValidationError("could not read validation output") from self.error

    def close_if_unstarted(self) -> None:
        if self.thread.ident is None:
            self.stream.close()


class ValidationRunner:
    """Run only approved host profiles, without shell parsing or model-supplied commands."""

    def __init__(
        self,
        workspace: LocalRepositoryWorkspace,
        policy: ValidationPolicy,
    ) -> None:
        self.workspace = workspace
        self.policy = policy

    def approved_profile(
        self, profile_name: str, *, proposal: CodingPlanProposal, approval: PlanApproval
    ) -> ValidationProfile:
        """Resolve the registered profile after checking plan approval."""
        if not isinstance(profile_name, str) or not profile_name:
            raise ValidationError("profile name must be a non-empty string")
        self._validate_authorization(profile_name, proposal, approval)
        profile = self.policy.profile_map[profile_name]
        if self.policy.require_isolation and profile.sandbox is None:
            raise ValidationError("validation policy requires an isolated profile")
        return profile

    def run(
        self,
        profile_name: str,
        *,
        proposal: CodingPlanProposal,
        approval: PlanApproval,
        sandbox_name: str | None = None,
        execution_id: str | None = None,
        operation_id: str | None = None,
    ) -> ValidationResult:
        """Execute one registered profile after revalidating plan and profile approval."""
        profile = self.approved_profile(profile_name, proposal=proposal, approval=approval)
        timeout = min(profile.timeout_seconds, self.policy.max_timeout_seconds)
        output_limit = min(profile.max_output_bytes, self.policy.max_output_bytes)
        command = (profile.executable, *profile.args)
        if profile.sandbox is not None:
            from agent_engineering.container_validation import run_container_validation

            return run_container_validation(
                self, profile, profile.sandbox, timeout, output_limit, sandbox_name,
                execution_id=execution_id, operation_id=operation_id,
            )
        environment = self._build_environment(dict(profile.environment))
        return self._execute(
            profile.name, command, environment, self.workspace.root, timeout, output_limit
        )

    @staticmethod
    def _execute(
        profile_name: str,
        command: tuple[str, ...],
        environment: dict[str, str],
        cwd: Path,
        timeout: float,
        output_limit: int,
    ) -> ValidationResult:
        """Run a bounded argv with a host-controlled cwd and environment."""
        started = time.monotonic()
        kwargs: dict[str, object] = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        try:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                close_fds=True,
                **kwargs,
            )
        except OSError as exc:
            error_text = f"validation process could not start: {exc}".encode(
                "utf-8", errors="replace"
            )
            return ValidationResult(
                profile_name, "failed", None, time.monotonic() - started,
                error_text[:output_limit].decode("utf-8", errors="replace"), "",
                len(error_text) > output_limit, False, command,
            )

        assert process.stdout is not None and process.stderr is not None
        stdout_capture = _BoundedCapture(process.stdout, output_limit)
        stderr_capture = _BoundedCapture(process.stderr, output_limit)
        try:
            stdout_capture.start()
            stderr_capture.start()
            try:
                exit_code = process.wait(timeout=timeout)
                status = "passed" if exit_code == 0 else "failed"
            except subprocess.TimeoutExpired:
                status = "timed_out"
                ValidationRunner._terminate(process)
                exit_code = process.poll()
            deadline = time.monotonic() + 2
            stdout_capture.join(deadline)
            stderr_capture.join(deadline)
        finally:
            ValidationRunner._terminate(process)
            stdout_capture.close_if_unstarted()
            stderr_capture.close_if_unstarted()

        return ValidationResult(
            profile_name=profile_name,
            status=status,
            exit_code=exit_code,
            duration_seconds=time.monotonic() - started,
            stdout=bytes(stdout_capture.data).decode("utf-8", errors="replace"),
            stderr=bytes(stderr_capture.data).decode("utf-8", errors="replace"),
            stdout_truncated=stdout_capture.truncated,
            stderr_truncated=stderr_capture.truncated,
            command=command,
        )

    def _validate_authorization(
        self,
        profile_name: str,
        proposal: CodingPlanProposal,
        approval: PlanApproval,
    ) -> None:
        if profile_name not in self.policy.profile_map:
            raise ValidationError("validation profile is not registered by the host")
        if approval.plan_id != proposal.plan.plan_id:
            raise ValidationError("approval belongs to a different plan")
        if approval.plan_version != proposal.plan.version:
            raise ValidationError("approval belongs to a different plan version")
        if approval.plan_fingerprint != proposal.fingerprint:
            raise ValidationError("approval fingerprint does not match the proposal")
        if profile_name not in proposal.permitted_validation_profiles:
            raise ValidationError("validation profile is not permitted by host planning policy")
        if profile_name not in approval.approved_validation_profiles:
            raise ValidationError("validation profile has not been approved")

    @staticmethod
    def _build_environment(configured: dict[str, str]) -> dict[str, str]:
        """Use only host-authored variables plus the minimum OS process variables."""
        environment: dict[str, str] = {}
        for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
            value = os.environ.get(key)
            if value is not None:
                environment[key] = value
        environment.update(configured)
        return environment

    @staticmethod
    def _terminate(process: subprocess.Popen[bytes]) -> None:
        """Terminate the process group where supported, then force-kill if needed."""
        if process.poll() is None:
            try:
                if os.name == "nt":
                    process.terminate()
                else:
                    os.killpg(process.pid, signal.SIGTERM)
            except OSError:
                if process.poll() is not None:
                    return
                process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    if os.name != "nt":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except OSError:
                    if process.poll() is None:
                        process.kill()
                process.wait()
