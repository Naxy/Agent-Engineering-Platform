"""Sequential end-to-end orchestration for repository-scoped coding tasks.

This first vertical slice is intentionally in-process. It does not persist runs,
perform automatic rollback, or expose tools to the patch generator.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from agent_engineering.coding_budget import coding_budget_context
from agent_engineering.coding_plan import (
    CodingPlanProposal,
    CodingTaskRequest,
    PlanApproval,
)
from agent_engineering.patch_application import (
    FilePatch,
    PatchApplicationResult,
    PatchPreview,
    ScopedPatchApplier,
)
from agent_engineering.repository_workspace import LocalRepositoryWorkspace
from agent_engineering.task_planning import Task
from agent_engineering.validation import ValidationResult, ValidationRunner


class CodingAgentError(RuntimeError):
    """Raised when a coding run cannot be safely prepared or executed."""


class CodingPatchGenerator(Protocol):
    """Generate file replacements from one task and bounded approved snapshots.

    Implementations receive no tools, filesystem handle, subprocess capability,
    approval service, or validation runner.
    """

    def generate(
        self,
        task: Task,
        *,
        approved_paths: tuple[str, ...],
        file_contents: Mapping[str, str | None],
    ) -> tuple[FilePatch, ...]:
        """Return exact-content patches for a subset of approved_paths."""


@dataclass(frozen=True, slots=True)
class CodingTaskOutcome:
    task_id: str
    status: str
    summary: str


@dataclass(frozen=True, slots=True)
class CodingRunReport:
    plan_id: str
    plan_fingerprint: str
    status: str
    task_outcomes: tuple[CodingTaskOutcome, ...]
    patch_previews: tuple[PatchPreview, ...]
    applied_patches: tuple[PatchApplicationResult, ...]
    validation_results: tuple[ValidationResult, ...]
    skipped_validation_profiles: tuple[str, ...]
    changed_paths: tuple[str, ...]
    failure_stage: str | None = None
    failure_category: str | None = None
    failure_message: str | None = None
    git_operations_performed: bool = False


class CodingAgentOrchestrator:
    """Compose planning, explicit approval, scoped patches, and validation."""

    def __init__(
        self,
        *,
        workspace: LocalRepositoryWorkspace,
        planner,
        patch_generator: CodingPatchGenerator,
        patch_applier: ScopedPatchApplier,
        validation_runner: ValidationRunner,
    ) -> None:
        if patch_applier.workspace.root != workspace.root:
            raise ValueError("patch applier must use the orchestrator workspace")
        if validation_runner.workspace.root != workspace.root:
            raise ValueError("validation runner must use the orchestrator workspace")
        self.workspace = workspace
        self.planner = planner
        self.patch_generator = patch_generator
        self.patch_applier = patch_applier
        self.validation_runner = validation_runner

    @staticmethod
    def _run_id(request: CodingTaskRequest) -> str | None:
        try:
            context = json.loads(request.repository_context)
        except (TypeError, ValueError):
            return None
        if not isinstance(context, dict):
            return None
        run_id = context.get("coding_run_id")
        return run_id if isinstance(run_id, str) and run_id else None

    def prepare(self, request: CodingTaskRequest) -> CodingPlanProposal:
        """Create a proposal only; this method never writes or runs commands."""
        run_id = self._run_id(request)
        if run_id is None:
            return self.planner.create_proposal(request)
        with coding_budget_context(run_id, "coding_plan", "plan"):
            return self.planner.create_proposal(request)

    def execute(
        self,
        proposal: CodingPlanProposal,
        approval: PlanApproval,
    ) -> CodingRunReport:
        """Execute approved tasks sequentially and validate with approved profiles."""
        run_id = self._run_id(proposal.request)
        if run_id is None:
            return self._execute(proposal, approval)
        return self._execute(proposal, approval)

    def _execute(
        self,
        proposal: CodingPlanProposal,
        approval: PlanApproval,
    ) -> CodingRunReport:
        """Execute while the proposal's durable run context is bound."""
        self._validate_approval(proposal, approval)
        task_outcomes: list[CodingTaskOutcome] = []
        previews: list[PatchPreview] = []
        applied: list[PatchApplicationResult] = []
        validations: list[ValidationResult] = []
        changed_paths: list[str] = []
        completed: set[str] = set()
        approved_scopes = {
            scope.task_id: scope.paths for scope in approval.approved_write_scopes
        }

        for task in self._topological_tasks(proposal):
            if not set(task.dependencies).issubset(completed):
                return self._failure_report(
                    proposal, task_outcomes, previews, applied, validations,
                    approval.approved_validation_profiles, changed_paths,
                    stage="task_dependency", category="DependencyNotCompleted",
                    message=f"dependencies for task {task.task_id} are not completed",
                )
            paths = approved_scopes.get(task.task_id, ())
            if not paths:
                task_outcomes.append(CodingTaskOutcome(
                    task.task_id, "completed", "No approved write paths; no patch generated."
                ))
                completed.add(task.task_id)
                continue

            try:
                run_id = self._run_id(proposal.request)
                if run_id is None:
                    patches, task_previews = self._prepare_task_patches(
                        task, paths, proposal, approval,
                    )
                else:
                    with coding_budget_context(run_id, "coding_patch", task.task_id):
                        patches, task_previews = self._prepare_task_patches(
                            task, paths, proposal, approval,
                        )
                # Preview the complete task patch set before applying any of it.
                previews.extend(task_previews)
                task_applied: list[PatchApplicationResult] = []
                for patch in patches:
                    result = self.patch_applier.apply(
                        patch, proposal=proposal, approval=approval, task_id=task.task_id
                    )
                    # Record each successful write immediately. A later failure
                    # must not hide already-applied changes from the run report.
                    task_applied.append(result)
                    applied.append(result)
                    if result.path not in changed_paths:
                        changed_paths.append(result.path)
                task_outcomes.append(CodingTaskOutcome(
                    task.task_id, "completed",
                    f"Applied {len(task_applied)} approved patch(es).",
                ))
                completed.add(task.task_id)
            except Exception as exc:
                task_outcomes.append(CodingTaskOutcome(
                    task.task_id, "failed", "Task stopped because an operation failed."
                ))
                return self._failure_report(
                    proposal, task_outcomes, previews, applied, validations,
                    approval.approved_validation_profiles, changed_paths,
                    stage="patch_generation_or_application",
                    category=type(exc).__name__, message=str(exc),
                )

        for index, profile_name in enumerate(approval.approved_validation_profiles):
            skipped_after_failure = approval.approved_validation_profiles[index + 1 :]
            try:
                result = self.validation_runner.run(
                    profile_name, proposal=proposal, approval=approval
                )
                validations.append(result)
                if result.status != "passed":
                    return CodingRunReport(
                        plan_id=proposal.plan.plan_id,
                        plan_fingerprint=proposal.fingerprint,
                        status="failed",
                        task_outcomes=tuple(task_outcomes),
                        patch_previews=tuple(previews),
                        applied_patches=tuple(applied),
                        validation_results=tuple(validations),
                        skipped_validation_profiles=skipped_after_failure,
                        changed_paths=tuple(changed_paths),
                        failure_stage="validation",
                        failure_category=result.status,
                        failure_message=f"Validation profile {profile_name!r} did not pass.",
                    )
            except Exception as exc:
                return CodingRunReport(
                    plan_id=proposal.plan.plan_id,
                    plan_fingerprint=proposal.fingerprint,
                    status="failed",
                    task_outcomes=tuple(task_outcomes),
                    patch_previews=tuple(previews),
                    applied_patches=tuple(applied),
                    validation_results=tuple(validations),
                    skipped_validation_profiles=(
                        approval.approved_validation_profiles[index:]
                    ),
                    changed_paths=tuple(changed_paths),
                    failure_stage="validation",
                    failure_category=type(exc).__name__,
                    failure_message=str(exc)[:1000],
                )

        return CodingRunReport(
            plan_id=proposal.plan.plan_id,
            plan_fingerprint=proposal.fingerprint,
            status="succeeded",
            task_outcomes=tuple(task_outcomes),
            patch_previews=tuple(previews),
            applied_patches=tuple(applied),
            validation_results=tuple(validations),
            skipped_validation_profiles=(
                () if approval.approved_validation_profiles
                else proposal.permitted_validation_profiles
            ),
            changed_paths=tuple(changed_paths),
        )

    def _prepare_task_patches(
        self, task: Task, paths: tuple[str, ...],
        proposal: CodingPlanProposal, approval: PlanApproval,
    ) -> tuple[tuple[FilePatch, ...], tuple[PatchPreview, ...]]:
        snapshots = self._read_snapshots(paths)
        patches = self._validate_generated_patches(
            self.patch_generator.generate(
                task, approved_paths=paths, file_contents=MappingProxyType(snapshots)
            ),
            paths,
        )
        previews = tuple(
            self.patch_applier.preview(
                patch, proposal=proposal, approval=approval, task_id=task.task_id
            )
            for patch in patches
        )
        return patches, previews

    def _read_snapshots(self, paths: Sequence[str]) -> dict[str, str | None]:
        snapshots: dict[str, str | None] = {}
        for path in paths:
            target = self.workspace.root.joinpath(*path.split("/"))
            if not target.exists() and not target.is_symlink():
                snapshots[path] = None
                continue
            # Existing symlinks, denied paths, binary files, and unreadable files
            # are rejected by the workspace's canonical resolver.
            snapshots[path] = self.workspace.read_file(path)
        return snapshots

    @staticmethod
    def _validate_generated_patches(
        generated: tuple[FilePatch, ...],
        approved_paths: Sequence[str],
    ) -> tuple[FilePatch, ...]:
        if not isinstance(generated, tuple):
            raise CodingAgentError("patch generator must return an immutable tuple")
        allowed = set(approved_paths)
        seen: set[str] = set()
        for patch in generated:
            if not isinstance(patch, FilePatch):
                raise CodingAgentError("patch generator returned a non-FilePatch value")
            if patch.path not in allowed:
                raise CodingAgentError(
                    f"generated path is outside this task's approved scope: {patch.path}"
                )
            if patch.path in seen:
                raise CodingAgentError(f"duplicate patch path: {patch.path}")
            seen.add(patch.path)
        return generated

    @staticmethod
    def _validate_approval(
        proposal: CodingPlanProposal, approval: PlanApproval
    ) -> None:
        if not isinstance(proposal, CodingPlanProposal):
            raise CodingAgentError("proposal must be a CodingPlanProposal")
        if not isinstance(approval, PlanApproval):
            raise CodingAgentError("an explicit PlanApproval is required")
        if approval.plan_id != proposal.plan.plan_id:
            raise CodingAgentError("approval belongs to a different plan")
        if approval.plan_version != proposal.plan.version:
            raise CodingAgentError("approval belongs to a different plan version")
        if approval.plan_fingerprint != proposal.fingerprint:
            raise CodingAgentError("approval fingerprint does not match the proposal")
        proposed = {scope.task_id: set(scope.paths) for scope in proposal.write_scopes}
        seen_tasks: set[str] = set()
        for scope in approval.approved_write_scopes:
            if scope.task_id in seen_tasks:
                raise CodingAgentError("approval contains duplicate task scopes")
            seen_tasks.add(scope.task_id)
            if scope.task_id not in proposed or not set(scope.paths).issubset(
                proposed[scope.task_id]
            ):
                raise CodingAgentError("approval write scope exceeds the proposal")
        if len(set(approval.approved_validation_profiles)) != len(
            approval.approved_validation_profiles
        ):
            raise CodingAgentError("approval contains duplicate validation profiles")
        if not set(approval.approved_validation_profiles).issubset(
            proposal.permitted_validation_profiles
        ):
            raise CodingAgentError("approval validation profiles exceed the proposal")

    @staticmethod
    def _topological_tasks(proposal: CodingPlanProposal) -> tuple[Task, ...]:
        ordered: list[Task] = []
        remaining = list(proposal.plan.tasks)
        completed: set[str] = set()
        while remaining:
            ready = [task for task in remaining if set(task.dependencies).issubset(completed)]
            if not ready:
                raise CodingAgentError("task dependency graph cannot be ordered")
            for task in ready:
                ordered.append(task)
                completed.add(task.task_id)
                remaining.remove(task)
        return tuple(ordered)

    @staticmethod
    def _failure_report(
        proposal: CodingPlanProposal,
        task_outcomes: list[CodingTaskOutcome],
        previews: list[PatchPreview],
        applied: list[PatchApplicationResult],
        validations: list[ValidationResult],
        skipped_profiles: Sequence[str],
        changed_paths: list[str],
        *,
        stage: str,
        category: str,
        message: str,
    ) -> CodingRunReport:
        return CodingRunReport(
            plan_id=proposal.plan.plan_id,
            plan_fingerprint=proposal.fingerprint,
            status="partially_applied" if applied else "failed",
            task_outcomes=tuple(task_outcomes),
            patch_previews=tuple(previews),
            applied_patches=tuple(applied),
            validation_results=tuple(validations),
            skipped_validation_profiles=tuple(skipped_profiles),
            changed_paths=tuple(changed_paths),
            failure_stage=stage,
            failure_category=category,
            failure_message=message[:1000],
        )
