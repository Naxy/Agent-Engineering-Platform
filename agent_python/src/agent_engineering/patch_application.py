"""Apply exact-content file replacements within an explicitly approved coding plan."""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import os
import stat
import tempfile
from copy import copy
from dataclasses import dataclass
from io import StringIO
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import RLock

from agent_engineering.coding_plan import CodingPlanProposal, PlanApproval
from agent_engineering.repository_workspace import LocalRepositoryWorkspace
from agent_engineering.workspace_mutation import MUTATION_LOCK_NAME, workspace_mutation


class PatchApplicationError(RuntimeError):
    """Raised when a scoped patch cannot be safely applied."""


class StaleFileContent(PatchApplicationError):
    """Raised when the file no longer matches the patch's expected content."""


@dataclass(frozen=True, slots=True)
class PatchApplicationPolicy:
    """Host-owned limits for one local patch applier."""

    max_file_bytes: int = 256 * 1024
    max_changed_files: int = 20
    max_total_written_bytes: int = 1024 * 1024
    max_preview_chars: int = 32_000

    def __post_init__(self) -> None:
        for name in (
            "max_file_bytes", "max_changed_files", "max_total_written_bytes",
            "max_preview_chars",
        ):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True, slots=True)
class FilePatch:
    """Replace one UTF-8 text file, guarded by its exact prior content.

    Use expected_content=None only when creating a new file. Parent directories
    must already exist; this operation never creates directories.
    """

    path: str
    expected_content: str | None
    replacement_content: str

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path:
            raise ValueError("path must be a non-empty repository-relative string")
        if self.expected_content is not None and not isinstance(self.expected_content, str):
            raise ValueError("expected_content must be a string or None")
        if not isinstance(self.replacement_content, str):
            raise ValueError("replacement_content must be a string")
        if "\x00" in self.replacement_content:
            raise ValueError("replacement_content cannot contain NUL bytes")
        if self.expected_content is not None and "\x00" in self.expected_content:
            raise ValueError("expected_content cannot contain NUL bytes")


@dataclass(frozen=True, slots=True)
class PatchApplicationResult:
    """Evidence for one successfully applied replacement."""

    path: str
    action: str
    previous_sha256: str | None
    replacement_sha256: str
    bytes_written: int
    changed_file_count: int
    total_written_bytes: int


@dataclass(frozen=True, slots=True)
class PatchPreview:
    """Bounded, non-mutating unified diff for one approved file replacement."""

    path: str
    action: str
    diff: str
    previous_sha256: str | None
    replacement_sha256: str


def _render_patch_diff(path: str, previous: str | None, replacement: str) -> str:
    """Render file history as a review diff, including incomplete final lines."""
    before = "/dev/null" if previous is None else f"a/{path}"
    after = f"b/{path}"
    if any(not character.isprintable() or character in '"\\' for character in path):
        before = before if previous is None else json.dumps(before)
        after = json.dumps(after)
    if previous is None and not replacement:
        return f"--- {before}\n+++ {after}\n"
    return "".join(
        line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n"
        for line in difflib.unified_diff(
            list(StringIO(previous or "")), list(StringIO(replacement)),
            fromfile=before, tofile=after,
        )
    )


class ScopedPatchApplier:
    """Apply bounded replacements only within a human-approved task scope.

    The workspace lock serializes cooperating local writers. The host controls
    other filesystem actors.
    """

    def __init__(
        self,
        workspace: LocalRepositoryWorkspace,
        policy: PatchApplicationPolicy | None = None,
    ) -> None:
        self.workspace = workspace
        self.policy = policy or PatchApplicationPolicy()
        self._lock = RLock()
        self._changed_paths: set[str] = set()
        self._total_written_bytes = 0

    def for_run(self) -> ScopedPatchApplier:
        """Keep host configuration and overrides with independent run counters."""
        applier = copy(self)
        applier._lock = RLock()
        applier._changed_paths = set()
        applier._total_written_bytes = 0
        return applier

    def preview(
        self,
        patch: FilePatch,
        *,
        proposal: CodingPlanProposal,
        approval: PlanApproval,
        task_id: str,
    ) -> PatchPreview:
        """Return a bounded unified diff without changing workspace files."""
        self._validate_approval(patch.path, proposal, approval, task_id)
        target = self._resolve_target(patch.path)
        replacement = patch.replacement_content.encode("utf-8")
        max_bytes = min(self.policy.max_file_bytes, self.workspace.policy.max_file_bytes)
        if len(replacement) > max_bytes:
            raise PatchApplicationError("replacement exceeds max_file_bytes")
        exists = os.path.lexists(target)
        if exists and target.is_symlink():
            raise PatchApplicationError("symbolic links cannot be modified")
        if exists and not target.is_file():
            raise PatchApplicationError("patch target is not a regular file")
        if patch.expected_content is None and exists:
            raise StaleFileContent("new-file target already exists")
        if patch.expected_content is not None and not exists:
            raise StaleFileContent("expected file no longer exists")
        try:
            previous = target.read_bytes() if exists else None
        except OSError as exc:
            raise PatchApplicationError("patch target cannot be read") from exc
        if previous is not None and len(previous) > max_bytes:
            raise PatchApplicationError("existing file exceeds max_file_bytes")
        if previous is None:
            current_text = None
        else:
            try:
                decoded = previous.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise PatchApplicationError("patch target is not UTF-8 text") from exc
            current_text = decoded.replace("\r\n", "\n").replace("\r", "\n")
        if current_text != patch.expected_content:
            raise StaleFileContent("file content differs from expected_content")

        diff = _render_patch_diff(patch.path, current_text, patch.replacement_content)
        if len(diff) > self.policy.max_preview_chars:
            raise PatchApplicationError("preview exceeds max_preview_chars")
        return PatchPreview(
            path=patch.path,
            action="updated" if exists else "created",
            diff=diff,
            previous_sha256=(
                hashlib.sha256(previous).hexdigest() if previous is not None else None
            ),
            replacement_sha256=hashlib.sha256(replacement).hexdigest(),
        )

    def apply(
        self,
        patch: FilePatch,
        *,
        proposal: CodingPlanProposal,
        approval: PlanApproval,
        task_id: str,
    ) -> PatchApplicationResult:
        """Validate approval and stale content, then atomically replace one file."""
        with workspace_mutation(self.workspace.root):
            return self._apply_locked(
                patch, proposal=proposal, approval=approval, task_id=task_id
            )

    def _apply_locked(
        self,
        patch: FilePatch,
        *,
        proposal: CodingPlanProposal,
        approval: PlanApproval,
        task_id: str,
    ) -> PatchApplicationResult:
        self._validate_approval(patch.path, proposal, approval, task_id)
        target = self._resolve_target(patch.path)
        replacement = patch.replacement_content.encode("utf-8")
        max_bytes = min(self.policy.max_file_bytes, self.workspace.policy.max_file_bytes)
        if len(replacement) > max_bytes:
            raise PatchApplicationError("replacement exceeds max_file_bytes")

        with self._lock:
            exists = os.path.lexists(target)
            if exists and target.is_symlink():
                raise PatchApplicationError("symbolic links cannot be modified")
            if exists and not target.is_file():
                raise PatchApplicationError("patch target is not a regular file")
            if patch.expected_content is None and exists:
                raise StaleFileContent("new-file target already exists")
            if patch.expected_content is not None and not exists:
                raise StaleFileContent("expected file no longer exists")

            try:
                previous = target.read_bytes() if exists else None
                previous_mode = stat.S_IMODE(target.stat().st_mode) if exists else None
            except OSError as exc:
                raise PatchApplicationError("patch target cannot be read") from exc
            if previous is not None and len(previous) > max_bytes:
                raise PatchApplicationError("existing file exceeds max_file_bytes")
            if previous is None:
                normalized_previous = None
            else:
                try:
                    decoded = previous.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise PatchApplicationError("patch target is not UTF-8 text") from exc
                normalized_previous = decoded.replace("\r\n", "\n").replace("\r", "\n")
            if normalized_previous != patch.expected_content:
                raise StaleFileContent("file content differs from expected_content")

            is_new_path = patch.path not in self._changed_paths
            next_file_count = len(self._changed_paths) + int(is_new_path)
            next_total_bytes = self._total_written_bytes + len(replacement)
            if next_file_count > self.policy.max_changed_files:
                raise PatchApplicationError("patch exceeds max_changed_files")
            if next_total_bytes > self.policy.max_total_written_bytes:
                raise PatchApplicationError("patch exceeds max_total_written_bytes")

            self._atomic_replace(target, replacement, previous_mode)
            self._changed_paths.add(patch.path)
            self._total_written_bytes = next_total_bytes
            return PatchApplicationResult(
                path=patch.path,
                action="updated" if exists else "created",
                previous_sha256=(
                    hashlib.sha256(previous).hexdigest() if previous is not None else None
                ),
                replacement_sha256=hashlib.sha256(replacement).hexdigest(),
                bytes_written=len(replacement),
                changed_file_count=len(self._changed_paths),
                total_written_bytes=self._total_written_bytes,
            )

    def observe_sha256(self, path: str) -> str | None:
        """Read a target hash through the same workspace path and symlink policy.

        None means the target does not exist. Hold the workspace mutation lock
        when using the hash to commit a reconciliation decision.
        """
        target = self._resolve_target(path)
        if not os.path.lexists(target):
            return None
        if target.is_symlink() or not target.is_file():
            raise PatchApplicationError("patch target is not a regular non-symlink file")
        try:
            content = target.read_bytes()
        except OSError as exc:
            raise PatchApplicationError("patch target cannot be read for reconciliation") from exc
        max_bytes = min(self.policy.max_file_bytes, self.workspace.policy.max_file_bytes)
        if len(content) > max_bytes:
            raise PatchApplicationError("patch target exceeds max_file_bytes")
        return hashlib.sha256(content).hexdigest()

    def _validate_approval(
        self,
        path: str,
        proposal: CodingPlanProposal,
        approval: PlanApproval,
        task_id: str,
    ) -> None:
        if approval.plan_id != proposal.plan.plan_id:
            raise PatchApplicationError("approval belongs to a different plan")
        if approval.plan_version != proposal.plan.version:
            raise PatchApplicationError("approval belongs to a different plan version")
        if approval.plan_fingerprint != proposal.fingerprint:
            raise PatchApplicationError("approval fingerprint does not match the proposal")
        if task_id not in {task.task_id for task in proposal.plan.tasks}:
            raise PatchApplicationError("task_id is not present in the approved plan")

        proposed = {scope.task_id: set(scope.paths) for scope in proposal.write_scopes}
        approved: dict[str, set[str]] = {}
        for scope in approval.approved_write_scopes:
            if scope.task_id in approved:
                raise PatchApplicationError("approval contains duplicate task scopes")
            approved[scope.task_id] = set(scope.paths)
            if not approved[scope.task_id].issubset(proposed.get(scope.task_id, set())):
                raise PatchApplicationError("approval expands the proposed write scope")
        if path not in approved.get(task_id, set()):
            raise PatchApplicationError("path is not approved for this task")

    def _resolve_target(self, path: str) -> Path:
        if "\x00" in path or "\\" in path:
            raise PatchApplicationError("path must use repository-relative POSIX syntax")
        relative = PurePosixPath(path)
        windows = PureWindowsPath(path)
        if (
            relative.is_absolute() or windows.is_absolute() or windows.drive
            or ".." in relative.parts or not relative.parts
            or relative.as_posix() != path
        ):
            raise PatchApplicationError("path must be a normalized relative path without traversal")

        denied_names = {name.casefold() for name in self.workspace.policy.denied_names}
        denied_patterns = tuple(
            pattern.casefold() for pattern in self.workspace.policy.denied_patterns
        )
        for part in relative.parts:
            folded = part.casefold()
            if (
                folded.startswith(".agent-patch-")
                or folded.split(":", 1)[0].rstrip(" .") == MUTATION_LOCK_NAME.casefold()
                or folded in denied_names
                or any(fnmatch.fnmatchcase(folded, pattern) for pattern in denied_patterns)
            ):
                raise PatchApplicationError("path is denied by workspace policy")

        parent_relative = PurePosixPath(*relative.parts[:-1]).as_posix()
        parent = self.workspace.root
        if parent_relative not in ("", "."):
            parent = self._resolve_existing_directory(parent_relative)
        target = parent / relative.parts[-1]
        try:
            parent.resolve(strict=True).relative_to(self.workspace.root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise PatchApplicationError("parent directory escapes the workspace") from exc
        if target.is_symlink():
            raise PatchApplicationError("symbolic links cannot be modified")
        return target

    def _resolve_existing_directory(self, relative: str) -> Path:
        current = self.workspace.root
        for part in PurePosixPath(relative).parts:
            current = current / part
            if current.is_symlink():
                raise PatchApplicationError("symbolic-link directories cannot be modified")
        try:
            resolved = current.resolve(strict=True)
            resolved.relative_to(self.workspace.root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise PatchApplicationError("parent directory must exist within the workspace") from exc
        if not resolved.is_dir():
            raise PatchApplicationError("parent path is not a directory")
        return resolved

    @staticmethod
    def _atomic_replace(target: Path, content: bytes, previous_mode: int | None) -> None:
        temporary_path: str | None = None
        try:
            descriptor, temporary_path = tempfile.mkstemp(
                prefix=".agent-patch-", suffix=".tmp", dir=target.parent
            )
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            if previous_mode is not None:
                os.chmod(temporary_path, previous_mode)
            os.replace(temporary_path, target)
            temporary_path = None
        except OSError as exc:
            raise PatchApplicationError("atomic file replacement failed") from exc
        finally:
            if temporary_path is not None:
                try:
                    os.unlink(temporary_path)
                except FileNotFoundError:
                    pass
