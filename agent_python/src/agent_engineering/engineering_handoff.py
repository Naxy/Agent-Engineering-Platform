"""Approved, durable Planner -> Engineer -> Reviewer coding handoffs."""

from __future__ import annotations

import json
from collections.abc import Mapping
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


class EngineeringHandoffError(ValueError):
    """Raised when an engineering handoff does not match its approved proposal."""


_ENGINEERING_HANDOFF_POLICY_VERSION = 1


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
        "engineering-execution-handoff",
        1,
        (
            RoleResultField("proposal_fingerprint", "string"),
            RoleResultField("status", "string"),
            RoleResultField("changed_paths", "array"),
            RoleResultField("validation_results", "array"),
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

    def execute(self, task: Task, dependencies: Mapping[str, str]) -> str:
        del task
        if self.approval is None:
            raise EngineeringHandoffError(
                "engineering execution requires explicit approval of the exact proposal"
            )
        handoff = json.loads(dependencies["plan_handoff"])
        if handoff.get("proposal_fingerprint") != self.proposal.fingerprint:
            raise EngineeringHandoffError("planner handoff does not match the coding proposal")
        report = self.orchestrator.execute(self.proposal, self.approval)
        return json.dumps(
            _coding_report_handoff(self.proposal, report),
            ensure_ascii=False,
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


def _coding_report_handoff(
    proposal: CodingPlanProposal, report: CodingRunReport,
) -> dict[str, object]:
    return {
        "proposal_fingerprint": proposal.fingerprint,
        "status": report.status,
        "changed_paths": list(report.changed_paths),
        "validation_results": [
            {"profile": item.profile_name, "status": item.status}
            for item in report.validation_results
        ],
        **(
            {"failure_stage": report.failure_stage}
            if report.failure_stage is not None else {}
        ),
        **(
            {"failure_category": report.failure_category}
            if report.failure_category is not None else {}
        ),
    }


class EngineeringHandoffCoordinator:
    """Persist a bounded Planner -> approved Engineer -> Reviewer DAG.

    The coding proposal is created by the existing M7 planner. This coordinator
    records a structured plan handoff, delegates approved implementation back
    to the M7 orchestrator, then passes bounded execution evidence to a host-
    supplied reviewer. It never grants role agents direct filesystem or shell
    access, and it never creates or infers a human approval.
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
    def _plan(proposal: CodingPlanProposal) -> TaskPlan:
        fingerprint = proposal.fingerprint
        return TaskPlan(
            plan_id=f"engineering-{fingerprint[:32]}",
            goal=(
                f"{proposal.request.goal} "
                f"[engineering-handoff-policy:{_ENGINEERING_HANDOFF_POLICY_VERSION}]"
            ),
            tasks=(
                Task(
                    "plan_handoff",
                    "Publish approved engineering plan",
                    (
                        "Publish the validated M7 coding proposal as a bounded structured "
                        f"handoff under host policy version {_ENGINEERING_HANDOFF_POLICY_VERSION}."
                    ),
                    acceptance_criteria=(
                        "Proposal fingerprint and task dependencies are preserved.",
                    ),
                ),
                Task(
                    "engineering_execution",
                    "Execute approved engineering tasks",
                    (
                        "Run the M7 Coding Agent only after explicit approval of this exact "
                        f"proposal under host policy version {_ENGINEERING_HANDOFF_POLICY_VERSION}."
                    ),
                    dependencies=("plan_handoff",),
                    acceptance_criteria=(
                        "Execution uses only the approved write scopes.",
                        "Validation uses only explicitly approved host profiles.",
                    ),
                ),
                Task(
                    "engineering_review",
                    "Review engineering evidence",
                    (
                        "Review the bounded execution report; do not approve or "
                        "disposition the change."
                    ),
                    dependencies=("plan_handoff", "engineering_execution"),
                    acceptance_criteria=(
                        "Review outcome and residual risks are returned as structured evidence.",
                        "Final acceptance remains a separate human decision.",
                    ),
                ),
            ),
        )

    @staticmethod
    def _assignments() -> tuple[TaskAssignment, ...]:
        return (
            TaskAssignment("plan_handoff", "planner"),
            TaskAssignment("engineering_execution", "engineer"),
            TaskAssignment("engineering_review", "reviewer"),
        )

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

    def submit(self, proposal: CodingPlanProposal) -> str:
        """Persist the handoff DAG only; no role runs and no code is changed."""
        if not isinstance(proposal, CodingPlanProposal):
            raise TypeError("proposal must be a CodingPlanProposal")
        return self._coordinator(proposal, None).submit(
            self._plan(proposal), self._assignments(),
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
        expected_id = coordinator.submit(self._plan(proposal), self._assignments())
        if expected_id != execution_id:
            raise EngineeringHandoffError(
                "execution ID does not match the persisted proposal and host role policy"
            )
        return coordinator.resume(execution_id)

    def load_status(
        self, execution_id: str, proposal: CodingPlanProposal,
    ) -> MultiAgentStatus | None:
        """Inspect durable role/dependency progress without executing agents."""
        return self._coordinator(proposal, None).load_status(execution_id)

    def load_report(
        self, execution_id: str, proposal: CodingPlanProposal,
    ) -> MultiAgentReport | None:
        """Inspect durable role handoffs without acquiring leases."""
        return self._coordinator(proposal, None).load_report(execution_id)
