"""In-process host boundary for durable Coding Agent runs."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_engineering.coding_agent import CodingAgentOrchestrator
from agent_engineering.coding_plan import (
    CodingPlanProposal,
    CodingTaskRequest,
    InMemoryPlanApprovalStore,
    PlanApprovalService,
    TaskWriteScope,
)
from agent_engineering.coding_run_handler import create_sqlite_coding_dispatcher
from agent_engineering.coding_run_worker import CodingRunExecutionContext
from agent_engineering.durable_coding import CodingRunRecord, CodingRunStatus
from agent_engineering.queue import InterventionConflict, QueueTaskStatus
from agent_engineering.task_planning import TaskStatus


@dataclass(frozen=True, slots=True)
class CodingHostStatus:
    run_id: str
    status: CodingRunStatus
    phase: str
    version: int
    proposal_fingerprint: str | None
    queue_status: QueueTaskStatus | None


class CodingHostConflict(ValueError):
    """The request conflicts with the durable review state."""


class CodingHostService:
    """Expose submission, approval, and inspection for one host-bound repository."""

    def __init__(
        self,
        database: str | Path,
        orchestrator: CodingAgentOrchestrator,
        *,
        repository_id: str,
        owner_id: str,
        execution_check: Callable[[CodingRunRecord], None] | None = None,
    ) -> None:
        self.repository_id = repository_id
        self.orchestrator = orchestrator
        self.dispatcher = create_sqlite_coding_dispatcher(
            database, orchestrator, repository_id=repository_id, owner_id=owner_id,
            execution_check=execution_check,
        )

    async def submit(self, run_id: str, request: CodingTaskRequest) -> CodingPlanProposal:
        """Persist a reviewable plan without publishing work to the execution queue."""
        if request.repository_id != self.repository_id:
            raise ValueError("request does not belong to the configured repository")
        now = datetime.now(UTC)
        initial = CodingRunRecord(
            run_id, self.repository_id, request, None, None,
            CodingRunStatus.QUEUED, "queued", 0, now, now,
        )
        run = await asyncio.to_thread(self.dispatcher.store.create_run, initial)
        if run.proposal is not None:
            return run.proposal

        async def prepare(context: CodingRunExecutionContext) -> CodingPlanProposal:
            current = await context.load_run()
            if current is None:
                raise KeyError(run_id)
            if current.proposal is not None:
                return current.proposal
            if current.status is CodingRunStatus.QUEUED:
                current = await context.save_run(
                    current.transition(CodingRunStatus.PREPARING), expected_version=current.version
                )
            if current.status is not CodingRunStatus.PREPARING:
                raise ValueError("run is not eligible for planning")
            proposal = await asyncio.to_thread(self.orchestrator.prepare, current.request)
            if any(task.status is not TaskStatus.PENDING for task in proposal.plan.tasks):
                raise ValueError("planning must produce an unexecuted task plan")
            await context.save_run(
                current.transition(CodingRunStatus.AWAITING_APPROVAL, proposal=proposal),
                expected_version=current.version,
            )
            return proposal

        return await self.dispatcher.worker.run_with_lease(run_id, prepare)

    async def approve(
        self,
        run_id: str,
        *,
        expected_fingerprint: str,
        approved_by: str,
        write_scopes: tuple[TaskWriteScope, ...] = (),
        validation_profiles: tuple[str, ...] = (),
    ) -> CodingHostStatus:
        """Persist an explicit decision and publish the approved run. Safe to retry."""
        if not isinstance(approved_by, str) or not approved_by.strip():
            raise ValueError("approved_by must be non-empty")
        actor = approved_by.strip()

        def reviewed(run: CodingRunRecord) -> CodingPlanProposal:
            if run.repository_id != self.repository_id:
                raise KeyError(run_id)
            if run.proposal is None or run.proposal.fingerprint != expected_fingerprint:
                raise CodingHostConflict("approval must match the persisted proposal fingerprint")
            return run.proposal

        async def persist(context: CodingRunExecutionContext) -> CodingRunRecord:
            run = await context.load_run()
            if run is None:
                raise KeyError(run_id)
            proposal = reviewed(run)
            if run.approval is not None:
                return run
            if run.status is not CodingRunStatus.AWAITING_APPROVAL:
                raise CodingHostConflict("run is not awaiting approval")
            approval = PlanApprovalService(InMemoryPlanApprovalStore()).approve(
                proposal, approved_by=actor, approved_write_scopes=write_scopes,
                approved_validation_profiles=validation_profiles,
            )
            return await context.save_run(
                run.transition(CodingRunStatus.APPROVED, approval=approval),
                expected_version=run.version,
            )

        run = await self._load_run(run_id)
        reviewed(run)
        if run.approval is None:
            run = await self.dispatcher.worker.run_with_lease(run_id, persist)
        proposal = reviewed(run)
        approval = run.approval
        assert approval is not None
        if (
            approval.approved_by != actor or approval.approved_write_scopes != write_scopes
            or approval.approved_validation_profiles != validation_profiles
        ):
            raise CodingHostConflict("run already has a different approval decision")
        await self.dispatcher.submit_approved(run_id, proposal, approval)
        return await self.load_status(run_id)

    async def reject(self, run_id: str, *, expected_fingerprint: str) -> CodingHostStatus:
        """Reject a pending proposal under the same lease used for approval."""
        await self._load_run(run_id)

        async def persist(context: CodingRunExecutionContext) -> None:
            run = await context.load_run()
            if run is None or run.repository_id != self.repository_id:
                raise KeyError(run_id)
            if run.proposal is None or run.proposal.fingerprint != expected_fingerprint:
                raise CodingHostConflict("rejection must match the persisted proposal fingerprint")
            if run.status is CodingRunStatus.REJECTED:
                return
            if run.status is not CodingRunStatus.AWAITING_APPROVAL:
                raise CodingHostConflict("only a pending proposal can be rejected")
            await context.save_run(
                run.transition(CodingRunStatus.REJECTED), expected_version=run.version,
            )

        await self.dispatcher.worker.run_with_lease(run_id, persist)
        return await self.load_status(run_id)

    async def cancel(self, run_id: str) -> None:
        run = await self._load_run(run_id)
        if run.status not in {
            CodingRunStatus.APPROVED, CodingRunStatus.EXECUTING, CodingRunStatus.VALIDATING,
        }:
            raise CodingHostConflict("run is not eligible for execution cancellation")
        try:
            await asyncio.to_thread(
                self.dispatcher.queue.request_cancellation, run_id, actor="local-operator",
            )
        except (KeyError, InterventionConflict) as exc:
            raise CodingHostConflict("run has no cancellable queue claim") from exc

    async def load_proposal(self, run_id: str) -> CodingPlanProposal | None:
        return (await self._load_run(run_id)).proposal

    async def load_status(self, run_id: str) -> CodingHostStatus:
        run = await self._load_run(run_id)
        queued = await asyncio.to_thread(self.dispatcher.queue.load, run_id)
        return CodingHostStatus(
            run.run_id, run.status, run.phase, run.version,
            run.proposal.fingerprint if run.proposal is not None else None,
            queued.status if queued is not None else None,
        )

    async def load_report(self, run_id: str) -> dict[str, Any] | None:
        await self._load_run(run_id)
        return await self.dispatcher.load_report(run_id)

    async def _load_run(self, run_id: str) -> CodingRunRecord:
        run = await asyncio.to_thread(self.dispatcher.store.load_run, run_id)
        if run is None or run.repository_id != self.repository_id:
            raise KeyError(run_id)
        return run
