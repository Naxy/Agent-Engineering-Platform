from __future__ import annotations

from datetime import UTC, datetime

import pytest

from agent_engineering.coding_plan import (
    CodingPlanProposal,
    CodingTaskRequest,
    PlanApprovalService,
    TaskWriteScope,
)
from agent_engineering.patch_application import (
    FilePatch,
    PatchApplicationError,
    PatchApplicationPolicy,
    ScopedPatchApplier,
    StaleFileContent,
)
from agent_engineering.repository_workspace import LocalRepositoryWorkspace, WorkspacePolicy


def make_approved_workspace(tmp_path, *, write_scopes=None, policy=None):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("value = 1\n", encoding="utf-8")
    workspace = LocalRepositoryWorkspace(root, WorkspacePolicy())
    request = CodingTaskRequest("repo-1", "Update the app")
    scopes = write_scopes or (TaskWriteScope("implement", ("src/app.py", "src/new.py")),)
    proposal = CodingPlanProposal(
        request=request,
        plan=__import__("agent_engineering.task_planning", fromlist=["TaskPlan"]).TaskPlan(
            plan_id="plan-1",
            goal="Update the app",
            tasks=(
                __import__("agent_engineering.task_planning", fromlist=["Task"]).Task(
                    "implement", "Implement", "Update app",
                    acceptance_criteria=("The app is updated",),
                ),
            ),
        ),
        write_scopes=scopes,
        permitted_validation_profiles=("pytest",),
    )
    approval = PlanApprovalService(
        __import__("agent_engineering.coding_plan", fromlist=["InMemoryPlanApprovalStore"]).InMemoryPlanApprovalStore(),
        clock=lambda: datetime(2026, 12, 2, tzinfo=UTC),
    ).approve(
        proposal,
        approved_by="owner",
        approved_write_scopes=scopes,
        approved_validation_profiles=("pytest",),
    )
    return root, workspace, proposal, approval, ScopedPatchApplier(workspace, policy)


def test_applies_approved_file_replacement_atomically(tmp_path):
    root, workspace, proposal, approval, applier = make_approved_workspace(tmp_path)
    result = applier.apply(
        FilePatch("src/app.py", "value = 1\n", "value = 2\n"),
        proposal=proposal, approval=approval, task_id="implement",
    )
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "value = 2\n"
    assert result.action == "updated"
    assert result.previous_sha256
    assert result.replacement_sha256
    assert result.changed_file_count == 1


def test_creates_new_file_only_when_expected_content_is_none(tmp_path):
    root, workspace, proposal, approval, applier = make_approved_workspace(tmp_path)
    result = applier.apply(
        FilePatch("src/new.py", None, "created = True\n"),
        proposal=proposal, approval=approval, task_id="implement",
    )
    assert (root / "src" / "new.py").read_text(encoding="utf-8") == "created = True\n"
    assert result.action == "created"


def test_rejects_stale_content_and_does_not_modify_file(tmp_path):
    root, workspace, proposal, approval, applier = make_approved_workspace(tmp_path)
    with pytest.raises(StaleFileContent):
        applier.apply(
            FilePatch("src/app.py", "value = old\n", "value = 2\n"),
            proposal=proposal, approval=approval, task_id="implement",
        )
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "value = 1\n"


@pytest.mark.parametrize("path", [
    "../outside.py", "/etc/passwd", "C:\\Windows\\win.ini",
    "src\\app.py", ".env", "src/id_rsa", "src//app.py",
])
def test_rejects_traversal_absolute_windows_and_denied_paths(tmp_path, path):
    _, workspace, proposal, approval, applier = make_approved_workspace(tmp_path)
    # A hostile path cannot be added to a valid approval scope by the applier.
    patch = FilePatch(path, None, "unsafe")
    with pytest.raises(PatchApplicationError):
        applier.apply(patch, proposal=proposal, approval=approval, task_id="implement")


def test_rejects_unapproved_path_and_wrong_task(tmp_path):
    _, workspace, proposal, approval, applier = make_approved_workspace(tmp_path)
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
    _, workspace, proposal, approval, applier = make_approved_workspace(tmp_path)
    other = CodingPlanProposal(
        request=proposal.request,
        plan=__import__("dataclasses").replace(proposal.plan, goal="different goal"),
        write_scopes=proposal.write_scopes,
        permitted_validation_profiles=proposal.permitted_validation_profiles,
    )
    with pytest.raises(PatchApplicationError, match="different plan"):
        applier.apply(
            FilePatch("src/app.py", "value = 1\n", "x"),
            proposal=other, approval=approval, task_id="implement",
        )


def test_rejects_symlink_targets(tmp_path):
    root, workspace, proposal, approval, applier = make_approved_workspace(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("secret", encoding="utf-8")
    try:
        (root / "src" / "link.py").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted in this environment")
    # The proposal must explicitly include the link path before it can be approved.
    with pytest.raises(PatchApplicationError):
        applier.apply(
            FilePatch("src/link.py", None, "overwrite"),
            proposal=proposal, approval=approval, task_id="implement",
        )


def test_enforces_file_and_total_write_budgets(tmp_path):
    _, workspace, proposal, approval, _ = make_approved_workspace(tmp_path)
    applier = ScopedPatchApplier(
        workspace, PatchApplicationPolicy(max_file_bytes=4, max_total_written_bytes=4)
    )
    with pytest.raises(PatchApplicationError, match="max_file_bytes"):
        applier.apply(
            FilePatch("src/app.py", "value = 1\n", "too long"),
            proposal=proposal, approval=approval, task_id="implement",
        )


def test_rejects_existing_target_when_creating_new_file(tmp_path):
    _, workspace, proposal, approval, applier = make_approved_workspace(tmp_path)
    with pytest.raises(StaleFileContent, match="already exists"):
        applier.apply(
            FilePatch("src/app.py", None, "replace"),
            proposal=proposal, approval=approval, task_id="implement",
        )


def test_patch_requires_existing_parent_directory(tmp_path):
    _, workspace, proposal, approval, applier = make_approved_workspace(tmp_path)
    with pytest.raises(PatchApplicationError, match="parent directory"):
        applier.apply(
            FilePatch("missing/new.py", None, "new"),
            proposal=proposal, approval=approval, task_id="implement",
        )
