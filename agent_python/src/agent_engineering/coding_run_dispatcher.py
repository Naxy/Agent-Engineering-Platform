"""Queue dispatcher for lease-fenced durable Coding Agent workers."""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from agent_engineering.coding_plan import CodingPlanProposal, PlanApproval
from agent_engineering.coding_run_store import CodingRunStore
from agent_engineering.coding_run_worker import AsyncCodingRunWorker, CodingRunExecutionContext
from agent_engineering.durable_coding import (
    CodingOperationKind,
    CodingOperationStatus,
    CodingRunRecord,
    CodingRunStatus,
)
from agent_engineering.queue import QueueLeaseLost, QueueTask, RunQueue
from agent_engineering.task_planning import TaskStatus
from agent_engineering.worker import WorkerLeaseLost


class CodingRunCancelled(RuntimeError):
    """Raised when an operator requests cancellation at a safe execution boundary."""


@dataclass(frozen=True, slots=True)
class DurableCodingDispatchResult:
    """Outcome of one durable Coding Agent queue claim."""

    task: QueueTask
    result: object | None = None
    error: str | None = None


class DurableCodingRunDispatcher:
    """Submit durable coding runs and dispatch them with queue heartbeats.

    Queue completion requires a terminal run and a committed final report.
    With SQLite backends, the run store, worker lease store, and queue must use
    the same database file so run fencing and queue ownership share one host DB.
    """

    def __init__(
        self,
        *,
        queue: RunQueue,
        store: CodingRunStore,
        worker: AsyncCodingRunWorker,
        owner_id: str,
        queue_lease_seconds: float = 60.0,
        retry_delay_seconds: float = 2.0,
        event_handler: Callable[[str, str], None] | None = None,
    ) -> None:
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("owner_id must be a non-empty string")
        if worker.store is not store:
            raise ValueError("dispatcher and worker must share the same CodingRunStore instance")
        if not math.isfinite(queue_lease_seconds) or queue_lease_seconds <= 0:
            raise ValueError("queue_lease_seconds must be finite and positive")
        if not math.isfinite(retry_delay_seconds) or retry_delay_seconds < 0:
            raise ValueError("retry_delay_seconds must be finite and not negative")
        self.queue = queue
        self.store = store
        self.worker = worker
        self.owner_id = owner_id
        self.queue_lease_seconds = queue_lease_seconds
        self.retry_delay_seconds = retry_delay_seconds
        self.event_handler = event_handler
        self._stop = asyncio.Event()
        self._active: dict[asyncio.Task, asyncio.Future[None]] = {}

    def _emit(self, event: str, run_id: str) -> None:
        if self.event_handler is None:
            return
        try:
            self.event_handler(event, run_id)
        except Exception:
            # Observability must not change durable dispatch behavior.
            return

    async def submit(
        self, record: CodingRunRecord, *, max_attempts: int = 3
    ) -> QueueTask:
        """Persist the queued run before publishing its run ID to the queue."""
        await asyncio.to_thread(self.store.create_run, record)
        return await asyncio.to_thread(
            self.queue.submit,
            record.run_id,
            record.run_id,
            max_attempts=max_attempts,
        )

    async def submit_approved(
        self,
        run_id: str,
        proposal: CodingPlanProposal,
        approval: PlanApproval,
        *,
        max_attempts: int = 3,
    ) -> QueueTask:
        """Commit explicit approval before making the run visible to the queue."""
        if any(task.status is not TaskStatus.PENDING for task in proposal.plan.tasks):
            raise ValueError("approved admission requires an unexecuted task plan")
        now = datetime.now(UTC)
        initial = CodingRunRecord(
            run_id, proposal.request.repository_id, proposal.request, None, None,
            CodingRunStatus.QUEUED, "queued", 0, now, now,
        )
        # Validate the approval binding before writing any admission state.
        approved = replace(
            initial, status=CodingRunStatus.APPROVED, proposal=proposal, approval=approval
        )
        run = await asyncio.to_thread(self.store.create_run, initial)

        def validate_snapshots(current: CodingRunRecord) -> None:
            if current.proposal is not None and current.proposal != approved.proposal:
                raise ValueError("run is already bound to a different proposal")
            if current.approval is not None and current.approval != approved.approval:
                raise ValueError("run is already bound to a different approval")

        async def admit(context: CodingRunExecutionContext) -> None:
            current = await context.load_run()
            if current is None:
                raise ValueError("admission requires a persisted coding run")
            validate_snapshots(current)
            if current.status is CodingRunStatus.QUEUED:
                current = await context.save_run(
                    current.transition(CodingRunStatus.PREPARING), expected_version=current.version
                )
            if current.status is CodingRunStatus.PREPARING:
                current = await context.save_run(
                    current.transition(CodingRunStatus.AWAITING_APPROVAL, proposal=proposal),
                    expected_version=current.version,
                )
            if current.status is CodingRunStatus.AWAITING_APPROVAL:
                current = await context.save_run(
                    current.transition(CodingRunStatus.APPROVED, approval=approval),
                    expected_version=current.version,
                )
            if current.approval is None:
                raise ValueError("coding run cannot be admitted from its current state")

        validate_snapshots(run)
        if run.approval is None:
            await self.worker.run_with_lease(run_id, admit)
        return await asyncio.to_thread(self.queue.submit, run_id, run_id, max_attempts=max_attempts)

    async def run_once(self) -> DurableCodingDispatchResult | None:
        """Claim one queue item, execute it, and finalize under the queue lease."""
        if self._stop.is_set():
            return None
        current_task = asyncio.current_task()
        finished = asyncio.get_running_loop().create_future()
        if current_task is not None:
            self._active[current_task] = finished
        try:
            return await self._dispatch_once()
        finally:
            if current_task is not None:
                self._active.pop(current_task)
            finished.set_result(None)

    async def _dispatch_once(self) -> DurableCodingDispatchResult | None:
        task = await asyncio.to_thread(
            self.queue.claim, self.owner_id, self.queue_lease_seconds
        )
        if task is None:
            return None

        current_claim = [task]
        claim_lock = asyncio.Lock()
        claim_lost = asyncio.Event()
        stop_heartbeat = asyncio.Event()

        async def heartbeat() -> None:
            interval = self.queue_lease_seconds / 3
            while True:
                try:
                    await asyncio.wait_for(stop_heartbeat.wait(), timeout=interval)
                    return
                except TimeoutError:
                    pass
                try:
                    async with claim_lock:
                        renewed = await asyncio.to_thread(
                            self.queue.renew,
                            current_claim[0],
                            self.queue_lease_seconds,
                        )
                        if renewed is not None:
                            current_claim[0] = renewed
                except Exception:
                    claim_lost.set()
                    return
                if renewed is None:
                    claim_lost.set()
                    return

        def ensure_claim() -> None:
            if claim_lost.is_set():
                raise WorkerLeaseLost(
                    f"dispatcher lost queue claim for coding run: {task.run_id}"
                )
            active_intervention = getattr(self.queue, "active_intervention", None)
            if callable(active_intervention):
                intervention = active_intervention(task.run_id)
                if intervention is not None and intervention.kind == "cancel":
                    raise CodingRunCancelled(task.run_id)

        heartbeat_task = asyncio.create_task(
            heartbeat(), name=f"coding-queue-lease-{task.run_id}"
        )
        self._emit("claimed", task.run_id)
        try:
            ensure_claim()
            try:
                report = await self.load_report(task.run_id)
                if report is None:
                    result = await self.worker.run(task.run_id, run_guard=ensure_claim)
                    if await self.load_report(task.run_id) is None:
                        raise ValueError(
                            "queue completion requires a terminal run and final report"
                        )
                    ensure_claim()
                else:
                    result = report
                    ensure_claim()
            except Exception as exc:
                if isinstance(exc, CodingRunCancelled) or self._cancellation_requested(task.run_id):
                    await self._persist_cancellation(task.run_id)
                    async with claim_lock:
                        cancelled = await asyncio.to_thread(self.queue.park, current_claim[0])
                    self._emit("cancelled", task.run_id)
                    return DurableCodingDispatchResult(
                        cancelled, result={"status": "cancelled"}, error="operator requested cancellation",
                    )
                return await self._retry(current_claim, claim_lock, exc)

            ensure_claim()
            async with claim_lock:
                completed = await asyncio.to_thread(
                    self.queue.complete, current_claim[0]
                )
            if completed.last_error == "RunCancelledError":
                await self._persist_cancellation(task.run_id)
                self._emit("cancelled", task.run_id)
                return DurableCodingDispatchResult(
                    completed, result={"status": "cancelled"},
                    error="operator requested cancellation",
                )
            self._emit("completed", task.run_id)
            return DurableCodingDispatchResult(completed, result=result)
        except QueueLeaseLost:
            current = await asyncio.to_thread(self.queue.load, task.run_id)
            return DurableCodingDispatchResult(
                current or current_claim[0],
                error="queue claim expired before finalization",
            )
        finally:
            stop_heartbeat.set()
            await asyncio.shield(heartbeat_task)

    def _cancellation_requested(self, run_id: str) -> bool:
        active_intervention = getattr(self.queue, "active_intervention", None)
        if not callable(active_intervention):
            return False
        intervention = active_intervention(run_id)
        return intervention is not None and intervention.kind == "cancel"

    async def _persist_cancellation(self, run_id: str) -> None:
        async def cancel(context: CodingRunExecutionContext) -> None:
            run = await context.load_run()
            if run is None or run.status in {
                CodingRunStatus.CANCELLED, CodingRunStatus.SUCCEEDED,
                CodingRunStatus.FAILED, CodingRunStatus.REJECTED,
            }:
                return
            await context.save_run(
                run.transition(CodingRunStatus.CANCELLED, phase="cancelled_by_operator"),
                expected_version=run.version,
            )

        await self.worker.run_with_lease(run_id, cancel)

    async def request_cancellation(self, run_id: str, *, actor: str):
        """Request cooperative cancellation and persist it immediately if still queued."""
        request = await asyncio.to_thread(
            self.queue.request_cancellation, run_id, actor=actor,
        )
        if request.decision == "cancelled":
            await self._persist_cancellation(run_id)
            self._emit("cancelled", run_id)
        return request

    async def load_report(self, run_id: str) -> dict[str, Any] | None:
        """Load the committed report for a terminal run without dispatching work."""
        return await asyncio.to_thread(self._completed_report, run_id)

    def _completed_report(self, run_id: str) -> dict[str, Any] | None:
        run = self.store.load_run(run_id)
        if run is None or run.status not in {
            CodingRunStatus.SUCCEEDED, CodingRunStatus.FAILED, CodingRunStatus.REJECTED,
            CodingRunStatus.CANCELLED,
        }:
            return None
        # Both the terminal run and a successful report are immutable once committed.
        for operation in reversed(self.store.list_operations(run_id)):
            if (
                operation.kind is CodingOperationKind.FINAL_REPORT
                and operation.status is CodingOperationStatus.SUCCEEDED
                and operation.result_json is not None
            ):
                return json.loads(operation.result_json)
        return None

    async def _retry(
        self,
        current_claim: list[QueueTask],
        claim_lock: asyncio.Lock,
        error: Exception,
    ) -> DurableCodingDispatchResult:
        try:
            async with claim_lock:
                task = current_claim[0]
                retried = await asyncio.to_thread(
                    self.queue.retry,
                    task,
                    f"{type(error).__name__}: {error}",
                    self.retry_delay_seconds,
                )
            self._emit("retry_scheduled", task.run_id)
            return DurableCodingDispatchResult(retried, error=retried.last_error)
        except QueueLeaseLost:
            task = current_claim[0]
            current = await asyncio.to_thread(self.queue.load, task.run_id)
            return DurableCodingDispatchResult(
                current or task, error="queue claim expired before retry"
            )

    async def run_forever(self, *, poll_interval: float = 0.5) -> None:
        if not math.isfinite(poll_interval) or poll_interval <= 0:
            raise ValueError("poll_interval must be finite and positive")
        self._stop.clear()
        while not self._stop.is_set():
            result = await self.run_once()
            if result is None:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=poll_interval)
                except TimeoutError:
                    pass

    async def shutdown(self) -> None:
        """Stop future claims and wait for currently executing dispatch calls."""
        self._stop.set()
        caller = asyncio.current_task()
        active = [finished for task, finished in self._active.items() if task is not caller]
        if active:
            await asyncio.gather(*(asyncio.shield(finished) for finished in active))
