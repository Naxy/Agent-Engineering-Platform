"""Approved, durable Planner -> per-task Engineer -> Reviewer coding handoffs."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType

from agent_engineering.coding_agent import CodingAgentOrchestrator, CodingRunReport
from agent_engineering.coding_plan import CodingPlanProposal, PlanApproval
from agent_engineering.multi_agent import (
    MultiAgentCoordinator,
    MultiAgentReport,
    MultiAgentStatus,
    RoleResultContract,
    RoleResultField,
    TaskAssignment,
)
from agent_engineering.task_execution_store import SQLiteTaskExecutionStore
from agent_engineering.task_planning import Task, TaskPlan

_ENGINEERING_HANDOFF_POLICY_VERSION = 2
_PLANNER_TASK_ID = "plan_handoff"
_VALIDATION_TASK_ID = "validation_handoff"
_REVIEW_TASK_ID = "engineering_review"
_ENGINEER_TASK_PREFIX = "engineer__"


class EngineeringHandoffError(ValueError):
    """Raised when an engineering handoff does not match its approved proposal."""


def _planner_contract() -> RoleResultContract:
    return RoleResultContract(
        "engineering-plan-handoff",
        1,
        (
            RoleResultField("proposal_fingerprint", "string"),
            RoleResultField("tasks", "array"),
            RoleResultField("write_scopes", "array"),
            RoleResultField("validation_profiles", "array"),
        ),
    )


def _engineer_contract() -> RoleResultContract:
    return RoleResultContract(
        "engineering-task-handoff",
        1,
        (
            RoleResultField("proposal_fingerprint", "string"),
            RoleResultField("task_id", "string"),
            RoleResultField("status", "string"),
            RoleResultField("changed_paths", "array"),
            RoleResultField("applied_patch_count", "integer"),
            RoleResultField("preview_count", "integer"),
            RoleResultField("validation_results", "array"),
            RoleResultField("skipped_validation_profiles", "array"),
            RoleResultField("failure_stage", "string", required=False),
            RoleResultField("failure_category", "string", required=False),
        ),
    )


def _review_contract() -> RoleResultContract:
    return RoleResultContract(
        "engineering-review-handoff",
        1,
        (
            RoleResultField("proposal_fingerprint", "string"),
            RoleResultField("decision", "string"),
            RoleResultField("findings", "array"),
            RoleResultField("residual_risks", "array"),
        ),
    )


def _engineer_task_id(task_id: str) -> str:
    return f"{_ENGINEER_TASK_PREFIX}{task_id}"


class _PlannerHandoffAgent:
    def __init__(self, proposal: CodingPlanProposal) -> None:
        self.proposal = proposal

    def execute(self, task: Task, dependencies: Mapping[str, str]) -> str:
        del task, dependencies
        proposal = self.proposal
        return json.dumps(
            {
                "proposal_fingerprint": proposal.fingerprint,
                "tasks": [
                    {
                        "task_id": item.task_id,
                        "title": item.title,
                        "description": item.description,
                        "dependencies": list(item.dependencies),
                        "acceptance_criteria": list(item.acceptance_criteria),
                        "assigned_role": "engineer",
                    }
                    for item in proposal.plan.tasks
                ],
                "write_scopes": [
                    {"task_id": item.task_id, "paths": list(item.paths)}
                    for item in proposal.write_scopes
                ],
                "validation_profiles": list(proposal.permitted_validation_profiles),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )


class _ApprovedCodingEngineerAgent:
    def __init__(
        self,
        orchestrator: CodingAgentOrchestrator,
        proposal: CodingPlanProposal,
        approval: PlanApproval | None,
    ) -> None:
        self.orchestrator = orchestrator
        self.proposal = proposal
        self.approval = approval
        self.tasks = {item.task_id: item for item in proposal.plan.tasks}

    def execute(self, task: Task, dependencies: Mapping[str, str]) -> str:
        if self.approval is None:
            raise EngineeringHandoffError(
                "engineering execution requires explicit approval of the exact proposal"
            )
        handoff = json.loads(dependencies[_PLANNER_TASK_ID])
        if handoff.get("proposal_fingerprint") != self.proposal.fingerprint:
            raise EngineeringHandoffError("planner handoff does not match the coding proposal")
        if task.task_id == _VALIDATION_TASK_ID:
            return self._validate_approved_plan()
        if not task.task_id.startswith(_ENGINEER_TASK_PREFIX):
            raise EngineeringHandoffError("unknown engineering task assignment")
        original_task_id = task.task_id.removeprefix(_ENGINEER_TASK_PREFIX)
        original_task = self.tasks.get(original_task_id)
        if original_task is None:
            raise EngineeringHandoffError("engineering task is not in the approved proposal")
        dependency_results: dict[str, str] = {}
        for dependency in original_task.dependencies:
            outer_id = _engineer_task_id(dependency)
            raw = dependencies.get(outer_id)
            if raw is None:
                raise EngineeringHandoffError(
                    f"approved dependency {dependency!r} has no completed handoff"
                )
            result = json.loads(raw)
            if (
                result.get("proposal_fingerprint") != self.proposal.fingerprint
                or result.get("task_id") != dependency
                or result.get("status") != "succeeded"
            ):
                raise EngineeringHandoffError(
                    f"approved dependency {dependency!r} did not complete successfully"
                )
            dependency_results[dependency] = raw
        return self._execute_one_task(original_task, dependency_results)

    def _execute_one_task(
        self, original_task: Task, dependency_results: Mapping[str, str],
    ) -> str:
        subtask = replace(original_task, dependencies=())
        subplan = TaskPlan(
            plan_id=self.proposal.plan.plan_id,
            goal=self.proposal.plan.goal,
            tasks=(subtask,),
            version=self.proposal.plan.version,
        )
        task_scopes = tuple(
            scope for scope in self.proposal.write_scopes
            if scope.task_id == original_task.task_id
        )
        subproposal = CodingPlanProposal(
            request=self.proposal.request,
            plan=subplan,
            write_scopes=task_scopes,
            permitted_validation_profiles=(),
        )
        approved_scopes = tuple(
            scope for scope in self.approval.approved_write_scopes
            if scope.task_id == original_task.task_id
        )
        subapproval = PlanApproval(
            plan_id=subproposal.plan.plan_id,
            plan_version=subproposal.plan.version,
            plan_fingerprint=subproposal.fingerprint,
            approved_by=self.approval.approved_by,
            approved_at=self.approval.approved_at,
            approved_write_scopes=approved_scopes,
            approved_validation_profiles=(),
        )
        report = self.orchestrator.execute(subproposal, subapproval)
        if report.status != "succeeded":
            raise EngineeringHandoffError(json.dumps(
                {
                    "task_id": original_task.task_id,
                    "status": report.status,
                    "changed_paths": list(report.changed_paths),
                    "failure_stage": report.failure_stage,
                    "failure_category": report.failure_category,
                },
                sort_keys=True,
                separators=(",", ":"),
            ))
        return json.dumps(
            {
                "proposal_fingerprint": self.proposal.fingerprint,
                "task_id": original_task.task_id,
                "status": "succeeded",
                "changed_paths": list(report.changed_paths),
                "applied_patch_count": len(report.applied_patches),
                "preview_count": len(report.patch_previews),
                "validation_results": [],
                "skipped_validation_profiles": [],
            },
            sort_keys=True,
            separators=(",", ":"),
        )

    def _validate_approved_plan(self) -> str:
        validation_results = []
        skipped = []
        failure_stage = None
        failure_category = None
        profiles = self.approval.approved_validation_profiles
        try:
            for index, profile_name in enumerate(profiles):
                result = self.orchestrator.validation_runner.run(
                    profile_name,
                    proposal=self.proposal,
                    approval=self.approval,
                )
                validation_results.append(
                    {"profile": result.profile_name, "status": result.status}
                )
                if result.status != "passed":
                    failure_stage = "validation"
                    failure_category = result.status
                    skipped = list(profiles[index + 1:])
                    break
        except Exception as exc:
            failure_stage = "validation"
            failure_category = type(exc).__name__
            skipped = list(profiles[len(validation_results):])
        return json.dumps(
            {
                "proposal_fingerprint": self.proposal.fingerprint,
                "task_id": _VALIDATION_TASK_ID,
                "status": "failed" if failure_stage else (
                    "succeeded" if profiles else "not_requested"
                ),
                "changed_paths": [],
                "applied_patch_count": 0,
                "preview_count": 0,
                "validation_results": validation_results,
                "skipped_validation_profiles": skipped,
                **({"failure_stage": failure_stage} if failure_stage else {}),
                **({"failure_category": failure_category} if failure_category else {}),
            },
            sort_keys=True,
            separators=(",", ":"),
        )


class _ReviewerHandoffAgent:
    def __init__(self, reviewer) -> None:
        self.reviewer = reviewer

    def execute(self, task: Task, dependencies: Mapping[str, str]) -> str:
        result = self.reviewer.execute(task, MappingProxyType(dict(dependencies)))
        if not isinstance(result, str) or not result.strip():
            raise EngineeringHandoffError("reviewer must return a structured review result")
        return result


class EngineeringHandoffCoordinator:
    """Persist a bounded Planner -> per-task approved Engineer -> Reviewer DAG.

    M7 remains the sole authority for coding proposals, approval fingerprints,
    write scopes, patch generation/application and validation. Each original
    coding subtask is a separate Engineer DAG node; the host derives a narrower
    per-task proposal/approval from the already-approved M7 proposal and passes
    it back through the M7 orchestrator. No role receives direct filesystem or
    shell access, and no human approval is inferred.
    """

    def __init__(
        self,
        store: SQLiteTaskExecutionStore,
        coding_orchestrator: CodingAgentOrchestrator,
        reviewer,
        *,
        owner_id: str,
    ) -> None:
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("owner_id must be non-empty")
        if not callable(getattr(reviewer, "execute", None)):
            raise TypeError("reviewer must implement the delegated-agent execute contract")
        self.store = store
        self.coding_orchestrator = coding_orchestrator
        self.reviewer = reviewer
        self.owner_id = owner_id

    @staticmethod
    def _plan(
        proposal: CodingPlanProposal, approval_identity: str | None = None,
    ) -> TaskPlan:
        fingerprint = proposal.fingerprint
        approval_binding = approval_identity or "pending"
        tasks = [
            Task(
                _PLANNER_TASK_ID,
                "Publish approved engineering plan",
                (
                    "Publish the validated M7 coding proposal as a bounded structured "
                    f"handoff under host policy version {_ENGINEERING_HANDOFF_POLICY_VERSION}."
                ),
                acceptance_criteria=(
                    "Proposal fingerprint, subtask dependencies and write scopes are preserved.",
                ),
            )
        ]
        for item in proposal.plan.tasks:
            tasks.append(Task(
                _engineer_task_id(item.task_id),
                item.title,
                (
                    f"Execute approved coding subtask {item.task_id}: {item.description} "
                    f"[host-policy:{_ENGINEERING_HANDOFF_POLICY_VERSION}]"
                ),
                dependencies=(
                    _PLANNER_TASK_ID,
                    *tuple(_engineer_task_id(dep) for dep in item.dependencies),
                ),
                acceptance_criteria=item.acceptance_criteria,
            ))
        engineer_ids = tuple(_engineer_task_id(item.task_id) for item in proposal.plan.tasks)
        tasks.append(Task(
            _VALIDATION_TASK_ID,
            "Validate completed engineering tasks",
            "Run only validation profiles explicitly approved for this exact coding proposal.",
            dependencies=engineer_ids,
            acceptance_criteria=(
                "Validation results identify every approved profile and its outcome.",
            ),
        ))
        tasks.append(Task(
            _REVIEW_TASK_ID,
            "Review engineering evidence",
            "Review bounded per-task and validation evidence; do not approve or disposition.",
            dependencies=(
                _PLANNER_TASK_ID,
                *engineer_ids,
                _VALIDATION_TASK_ID,
            ),
            acceptance_criteria=(
                "Review outcome and residual risks are returned as structured evidence.",
                "Final acceptance remains a separate human decision.",
            ),
        ))
        return TaskPlan(
            plan_id=f"engineering-{fingerprint[:32]}",
            goal=(
                f"{proposal.request.goal} "
                f"[engineering-handoff-policy:{_ENGINEERING_HANDOFF_POLICY_VERSION}] "
                f"[approval:{approval_binding}]"
            ),
            tasks=tuple(tasks),
        )

    @staticmethod
    def _assignments(proposal: CodingPlanProposal) -> tuple[TaskAssignment, ...]:
        assignments = [
            TaskAssignment(_PLANNER_TASK_ID, "planner"),
            *(
                TaskAssignment(_engineer_task_id(item.task_id), "engineer")
                for item in proposal.plan.tasks
            ),
            TaskAssignment(_VALIDATION_TASK_ID, "engineer"),
            TaskAssignment(_REVIEW_TASK_ID, "reviewer"),
        ]
        return tuple(assignments)

    def _coordinator(
        self, proposal: CodingPlanProposal, approval: PlanApproval | None,
    ) -> MultiAgentCoordinator:
        agents = {
            "planner": _PlannerHandoffAgent(proposal),
            "engineer": _ApprovedCodingEngineerAgent(
                self.coding_orchestrator, proposal, approval,
            ),
            "reviewer": _ReviewerHandoffAgent(self.reviewer),
        }
        return MultiAgentCoordinator(
            self.store,
            agents,
            owner_id=self.owner_id,
            max_parallel_tasks=1,
            role_contracts={
                "planner": _planner_contract(),
                "engineer": _engineer_contract(),
                "reviewer": _review_contract(),
            },
        )

    @staticmethod
    def _approval_identity(approval: PlanApproval) -> str:
        payload = {
            "plan_id": approval.plan_id,
            "plan_version": approval.plan_version,
            "plan_fingerprint": approval.plan_fingerprint,
            "approved_by": approval.approved_by,
            "approved_at": approval.approved_at.isoformat(),
            "approved_write_scopes": [
                {"task_id": scope.task_id, "paths": list(scope.paths)}
                for scope in approval.approved_write_scopes
            ],
            "approved_validation_profiles": list(approval.approved_validation_profiles),
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def submit(self, proposal: CodingPlanProposal) -> str:
        """Persist the pre-approval handoff DAG only; no role runs or code writes."""
        if not isinstance(proposal, CodingPlanProposal):
            raise TypeError("proposal must be a CodingPlanProposal")
        return self._coordinator(proposal, None).submit(
            self._plan(proposal), self._assignments(proposal),
        )

    def resume(
        self,
        execution_id: str,
        proposal: CodingPlanProposal,
        approval: PlanApproval,
    ) -> MultiAgentReport:
        """Resume only after M7 validates approval against the exact proposal."""
        if not isinstance(proposal, CodingPlanProposal):
            raise TypeError("proposal must be a CodingPlanProposal")
        if not isinstance(approval, PlanApproval):
            raise EngineeringHandoffError("an explicit PlanApproval is required")
        try:
            self.coding_orchestrator._validate_approval(proposal, approval)
        except Exception as exc:
            raise EngineeringHandoffError(
                "approval does not match the exact coding proposal"
            ) from exc
        coordinator = self._coordinator(proposal, approval)
        provisional_id = self._coordinator(proposal, None).submit(
            self._plan(proposal), self._assignments(proposal),
        )
        approved_plan = self._plan(proposal, self._approval_identity(approval))
        approved_id = coordinator.submit(approved_plan, self._assignments(proposal))
        if execution_id not in {provisional_id, approved_id}:
            raise EngineeringHandoffError(
                "execution ID does not match the persisted proposal, approval and host policy"
            )
        return coordinator.resume(approved_id)

    def load_status(
        self,
        execution_id: str,
        proposal: CodingPlanProposal,
        approval: PlanApproval | None = None,
    ) -> MultiAgentStatus | None:
        """Inspect durable role/dependency progress without executing agents."""
        if approval is None:
            plan = self._plan(proposal)
            coordinator = self._coordinator(proposal, None)
        else:
            try:
                self.coding_orchestrator._validate_approval(proposal, approval)
            except Exception as exc:
                raise EngineeringHandoffError(
                    "approval does not match the exact coding proposal"
                ) from exc
            plan = self._plan(proposal, self._approval_identity(approval))
            coordinator = self._coordinator(proposal, approval)
        expected_id = coordinator.submit(plan, self._assignments(proposal))
        if expected_id != execution_id:
            return None
        return coordinator.load_status(execution_id)

    def load_report(
        self,
        execution_id: str,
        proposal: CodingPlanProposal,
        approval: PlanApproval | None = None,
    ) -> MultiAgentReport | None:
        """Inspect durable role handoffs without acquiring leases."""
        if approval is None:
            plan = self._plan(proposal)
            coordinator = self._coordinator(proposal, None)
        else:
            try:
                self.coding_orchestrator._validate_approval(proposal, approval)
            except Exception as exc:
                raise EngineeringHandoffError(
                    "approval does not match the exact coding proposal"
                ) from exc
            plan = self._plan(proposal, self._approval_identity(approval))
            coordinator = self._coordinator(proposal, approval)
        expected_id = coordinator.submit(plan, self._assignments(proposal))
        if expected_id != execution_id:
            return None
        return coordinator.load_report(execution_id)
