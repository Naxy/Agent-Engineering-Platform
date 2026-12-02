from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from agent_engineering.coding_plan import (
    CodingPlanProposal,
    CodingTaskRequest,
    InMemoryPlanApprovalStore,
    PlanApprovalService,
    TaskWriteScope,
)
from agent_engineering.patch_application import (
    FilePatch,
    PatchApplicationError,
    PatchApplicationPolicy,
    PatchPreview,
    ScopedPatchApplier,
    StaleFileContent,
)
from agent_engineering.repository_workspace import LocalRepositoryWorkspace, WorkspacePolicy
from agent_engineering.task_planning import Task, TaskPlan


def make_approved_workspace(tmp_path, *, write_scopes=None, policy=None):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "app.py").write_text("value = 1\n", encoding="utf-8")
    workspace = LocalRepositoryWorkspace(root, WorkspacePolicy())
    scopes = write_scopes or (TaskWriteScope("implement", ("src/app.py", "src/new.py")),)
    proposal = CodingPlanProposal(
        request=CodingTaskRequest("repo-1", "Update the app"),
        plan=TaskPlan(
            plan_id="plan-1",
            goal="Update the app",
            tasks=(Task(
                "implement", "Implement", "Update app",
                acceptance_criteria=("The app is updated",),
            ),),
        ),
        write_scopes=scopes,
        permitted_validation_profiles=("pytest",),
    )
    approval = PlanApprovalService(
        InMemoryPlanApprovalStore(),
        clock=lambda: datetime(2026, 12, 2, tzinfo=UTC),
    ).approve(
        proposal, approved_by="owner", approved_write_scopes=scopes,
        approved_validation_profiles=("pytest",),
    )
    return root, workspace, proposal, approval, ScopedPatchApplier(workspace, policy)


def test_applies_approved_file_replacement_atomically(tmp_path):
    root, _, proposal, approval, applier = make_approved_workspace(tmp_path)
    result = applier.apply(
        FilePatch("src/app.py", "value = 1\n", "value = 2\n"),
        proposal=proposal, approval=approval, task_id="implement",
    )
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "value = 2\n"
    assert result.action == "updated"
    assert result.previous_sha256 and result.replacement_sha256
    assert result.changed_file_count == 1


def test_creates_new_file_only_when_expected_content_is_none(tmp_path):
    root, _, proposal, approval, applier = make_approved_workspace(tmp_path)
    result = applier.apply(
        FilePatch("src/new.py", None, "created = True\n"),
        proposal=proposal, approval=approval, task_id="implement",
    )
    assert (root / "src" / "new.py").read_text(encoding="utf-8") == "created = True\n"
    assert result.action == "created"


def test_rejects_stale_content_and_does_not_modify_file(tmp_path):
    root, _, proposal, approval, applier = make_approved_workspace(tmp_path)
    with pytest.raises(StaleFileContent):
        applier.apply(
            FilePatch("src/app.py", "value = old\n", "value = 2\n"),
            proposal=proposal, approval=approval, task_id="implement",
        )
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "value = 1\n"


@pytest.mark.parametrize("path", [
    "../outside.py", "/etc/passwd", "C:\\Windows\\win.ini",
    "src\\app.py", "src//app.py",
])
def test_rejects_traversal_absolute_windows_and_non_normalized_paths(tmp_path, path):
    _, _, proposal, approval, applier = make_approved_workspace(tmp_path)
    with pytest.raises(PatchApplicationError):
        applier._resolve_target(path)


def test_rejects_unapproved_path_and_wrong_task(tmp_path):
    _, _, proposal, approval, applier = make_approved_workspace(tmp_path)
    with pytest.raises(PatchApplicationError, match="not approved"):
        applier.apply(
            FilePatch("README.md", None, "no"),
            proposal=proposal, approval=approval, task_id="implement",
        )
    with pytest.raises(PatchApplicationError, match="task_id"):
        applier.apply(
            FilePatch("src/app.py", "value = 1\n", "x"),
            proposal=proposal, approval=approval, task_id="missing",
        )


def test_rejects_approval_for_another_proposal(tmp_path):
    _, _, proposal, approval, applier = make_approved_workspace(tmp_path)
    other = replace(proposal, plan=replace(proposal.plan, goal="different goal"))
    with pytest.raises(PatchApplicationError, match="fingerprint"):
        applier.apply(
            FilePatch("src/app.py", "value = 1\n", "x"),
            proposal=other, approval=approval, task_id="implement",
        )


def test_rejects_symlink_targets(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    outside = tmp_path / "outside.py"
    outside.write_text("secret", encoding="utf-8")
    try:
        (root / "src" / "link.py").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted in this environment")
    scopes = (TaskWriteScope("implement", ("src/link.py",)),)
    _, _, proposal, approval, applier = make_approved_workspace(
        tmp_path, write_scopes=scopes
    )
    with pytest.raises(PatchApplicationError, match="symbolic"):
        applier.apply(
            FilePatch("src/link.py", "secret", "overwrite"),
            proposal=proposal, approval=approval, task_id="implement",
        )
    assert outside.read_text(encoding="utf-8") == "secret"


def test_rejects_denied_secret_paths_even_if_in_approval_scope(tmp_path):
    scopes = (TaskWriteScope("implement", (".env",)),)
    _, _, proposal, approval, applier = make_approved_workspace(
        tmp_path, write_scopes=scopes
    )
    with pytest.raises(PatchApplicationError, match="denied"):
        applier.apply(
            FilePatch(".env", None, "TOKEN=unsafe"),
            proposal=proposal, approval=approval, task_id="implement",
        )


def test_enforces_file_size_budget(tmp_path):
    _, workspace, proposal, approval, _ = make_approved_workspace(tmp_path)
    applier = ScopedPatchApplier(
        workspace, PatchApplicationPolicy(max_file_bytes=4, max_total_written_bytes=100)
    )
    with pytest.raises(PatchApplicationError, match="max_file_bytes"):
        applier.apply(
            FilePatch("src/app.py", "value = 1\n", "too long"),
            proposal=proposal, approval=approval, task_id="implement",
        )


def test_enforces_changed_file_count_budget(tmp_path):
    scopes = (TaskWriteScope("implement", ("src/app.py", "src/new.py")),)
    root, workspace, proposal, approval, _ = make_approved_workspace(
        tmp_path, write_scopes=scopes
    )
    applier = ScopedPatchApplier(workspace, PatchApplicationPolicy(max_changed_files=1))
    applier.apply(
        FilePatch("src/app.py", "value = 1\n", "value = 2\n"),
        proposal=proposal, approval=approval, task_id="implement",
    )
    with pytest.raises(PatchApplicationError, match="max_changed_files"):
        applier.apply(
            FilePatch("src/new.py", None, "new = True\n"),
            proposal=proposal, approval=approval, task_id="implement",
        )
    assert not (root / "src" / "new.py").exists()


def test_rejects_existing_target_when_creating_new_file(tmp_path):
    _, _, proposal, approval, applier = make_approved_workspace(tmp_path)
    with pytest.raises(StaleFileContent, match="already exists"):
        applier.apply(
            FilePatch("src/app.py", None, "replace"),
            proposal=proposal, approval=approval, task_id="implement",
        )


def test_patch_requires_existing_parent_directory(tmp_path):
    scopes = (TaskWriteScope("implement", ("missing/new.py",)),)
    _, _, proposal, approval, applier = make_approved_workspace(
        tmp_path, write_scopes=scopes
    )
    with pytest.raises(PatchApplicationError, match="parent directory"):
        applier.apply(
            FilePatch("missing/new.py", None, "new"),
            proposal=proposal, approval=approval, task_id="implement",
        )


def test_atomic_replace_failure_preserves_original_and_cleans_temp(tmp_path, monkeypatch):
    root, _, proposal, approval, applier = make_approved_workspace(tmp_path)

    def fail_replace(source, target):
        raise OSError("simulated replace failure")

    monkeypatch.setattr("agent_engineering.patch_application.os.replace", fail_replace)
    with pytest.raises(PatchApplicationError, match="atomic"):
        applier.apply(
            FilePatch("src/app.py", "value = 1\n", "value = 2\n"),
            proposal=proposal, approval=approval, task_id="implement",
        )
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "value = 1\n"
    assert not list((root / "src").glob(".agent-patch-*.tmp"))



def test_crlf_file_matches_universal_newline_expected_content(tmp_path):
    root, _, proposal, approval, applier = make_approved_workspace(tmp_path)
    (root / "src" / "app.py").write_bytes(b"value = 1\r\n")
    applier.apply(
        FilePatch("src/app.py", "value = 1\n", "value = 2\n"),
        proposal=proposal, approval=approval, task_id="implement",
    )
    assert (root / "src" / "app.py").read_bytes() == b"value = 2\n"


def test_enforces_total_written_bytes_budget(tmp_path):
    _, workspace, proposal, approval, _ = make_approved_workspace(tmp_path)
    applier = ScopedPatchApplier(
        workspace, PatchApplicationPolicy(max_total_written_bytes=4)
    )
    with pytest.raises(PatchApplicationError, match="max_total_written_bytes"):
        applier.apply(
            FilePatch("src/app.py", "value = 1\n", "value = 2\n"),
            proposal=proposal, approval=approval, task_id="implement",
        )



def test_preview_returns_diff_without_mutating_workspace(tmp_path):
    root, _, proposal, approval, applier = make_approved_workspace(tmp_path)
    preview = applier.preview(
        FilePatch("src/app.py", "value = 1\n", "value = 2\n"),
        proposal=proposal, approval=approval, task_id="implement",
    )
    assert isinstance(preview, PatchPreview)
    assert preview.action == "updated"
    assert "-value = 1" in preview.diff
    assert "+value = 2" in preview.diff
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "value = 1\n"


def test_preview_rejects_stale_content(tmp_path):
    _, _, proposal, approval, applier = make_approved_workspace(tmp_path)
    with pytest.raises(StaleFileContent):
        applier.preview(
            FilePatch("src/app.py", "old value\n", "new value\n"),
            proposal=proposal, approval=approval, task_id="implement",
        )
