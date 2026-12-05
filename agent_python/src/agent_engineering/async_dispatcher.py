"""Native async dispatcher for durable Agent run queues."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from agent_engineering.agent import RunGuardRejected
from agent_engineering.async_agent import AsyncAgent
from agent_engineering.checkpoint import CheckpointLeaseRejected, RunStatus
from agent_engineering.dispatch_events import DispatchEvent, DispatchEventType
from agent_engineering.execution import (
    ToolExecutionPreviouslyFailed,
    ToolOutcomeUnknown,
)
from agent_engineering.metrics import MetricKind, MetricsRecorder, record_metric
from agent_engineering.queue import QueueLeaseLost, QueueTask, RunQueue, SQLiteRunQueue
from agent_engineering.runtime import AgentRunResult
from agent_engineering.runtime_control import RunControl
from agent_engineering.worker import (
    AsyncAgentWorker,
    WorkerLeaseLost,
    WorkerLeaseUnavailable,
)


@dataclass(frozen=True, slots=True)
class AsyncDispatchResult:
    """Outcome of one asynchronous queue claim attempt."""

    task: QueueTask
    agent_result: AgentRunResult | None = None
    error: str | None = None
    paused: bool = False


class _InterventionPaused(RunGuardRejected):
    """Exit at an execution boundary without failing the checkpoint."""


class AsyncRunDispatcher:
    """Dispatch durable queue tasks to an AsyncAgentWorker."""

    def __init__(
        self,
        *,
        queue: RunQueue,
        agent: AsyncAgent,
        worker: AsyncAgentWorker,
        owner_id: str,
        queue_lease_seconds: float = 60.0,
        retry_delay_seconds: float = 2.0,
        event_handler: Callable[[DispatchEvent], None] | None = None,
        metrics_recorder: MetricsRecorder | None = None,
        enable_interventions: bool = False,
    ) -> None:
        if not math.isfinite(queue_lease_seconds) or queue_lease_seconds <= 0:
            raise ValueError("queue_lease_seconds must be finite and positive")
        if not math.isfinite(retry_delay_seconds) or retry_delay_seconds < 0:
            raise ValueError("retry_delay_seconds must be finite and not negative")
        if agent.checkpoint_store is None:
            raise ValueError("dispatcher AsyncAgent requires a checkpoint_store")
        if worker.agent is not agent:
            raise ValueError("worker must wrap the dispatcher's AsyncAgent instance")
        if enable_interventions and not isinstance(queue, SQLiteRunQueue):
            raise TypeError("intervention support requires SQLiteRunQueue")
        self.queue = queue
        self.agent = agent
        self.worker = worker
        self.owner_id = owner_id
        self.queue_lease_seconds = queue_lease_seconds
        self.retry_delay_seconds = retry_delay_seconds
        self.event_handler = event_handler
        self.metrics_recorder = metrics_recorder
        self._intervention_queue = queue if enable_interventions else None
        self._stop = asyncio.Event()
        self._active: set[asyncio.Task] = set()

    def _emit(
        self,
        event_type: DispatchEventType,
        task: QueueTask | None = None,
        *,
        status: str | None = None,
        error_type: str | None = None,
        duration_ms: float | None = None,
    ) -> bool:
        """Deliver optional metadata-only events without affecting dispatch semantics."""
        event = DispatchEvent.create(
            event_type,
            dispatcher_id=self.owner_id,
            run_id=task.run_id if task is not None else None,
            worker_id=self.worker.owner_id,
            attempt=task.attempts if task is not None else None,
            queue_lease_token=task.lease_token if task is not None else None,
            status=status,
            error_type=error_type,
            duration_ms=duration_ms,
        )
        record_metric(
            self.metrics_recorder,
            "dispatcher.events",
            1,
            labels={"event_type": event_type.value},
        )
        if duration_ms is not None:
            metric_labels = {"status": status} if status else None
            record_metric(
                self.metrics_recorder,
                "dispatcher.duration_ms",
                duration_ms,
                kind=MetricKind.OBSERVATION,
                labels=metric_labels,
            )
        if self.event_handler is None:
            return True
        try:
            self.event_handler(event)
        except Exception:
            return False
        return True

    async def submit(
        self, user_input: str, *, run_id: str | None = None, max_attempts: int = 3
    ) -> QueueTask:
        """Persist a task without blocking the event loop."""
        identifier = run_id or str(uuid4())
        return await asyncio.to_thread(
            self.queue.submit, identifier, user_input, max_attempts=max_attempts
        )

    async def run_once(self) -> AsyncDispatchResult | None:
        """Claim and execute one task with an asyncio queue-lease heartbeat."""
        if self._stop.is_set():
            return None
        task = await asyncio.to_thread(
            self.queue.claim, self.owner_id, self.queue_lease_seconds
        )
        if task is None:
            return None
        if self._stop.is_set():
            retried = await asyncio.to_thread(
                self.queue.retry, task, "dispatcher shutting down", 0
            )
            self._emit(
                DispatchEventType.RETRY_SCHEDULED,
                retried,
                status="pending",
                error_type="DispatcherShuttingDown",
            )
            return None

        dispatch_started = time.perf_counter()
        current_claim = [task]
        intervention_queue = self._intervention_queue

        def check_intervention() -> None:
            if (
                intervention_queue is not None
                and intervention_queue.active_intervention(task.run_id) is not None
            ):
                raise _InterventionPaused(task.run_id)
        if task.attempts == 1:
            record_metric(
                self.metrics_recorder,
                "queue.wait_duration_seconds",
                max(0.0, time.time() - task.created_at),
                kind=MetricKind.OBSERVATION,
            )
        self._emit(DispatchEventType.CLAIM_ACQUIRED, task, status="claimed")
        self._emit(DispatchEventType.DISPATCH_STARTED, task, status="running")
        queue_lease_loss_reported = False

        def report_queue_lease_loss(error_type: str = "QueueLeaseLost") -> None:
            nonlocal queue_lease_loss_reported
            if queue_lease_loss_reported:
                return
            queue_lease_loss_reported = True
            self._emit(
                DispatchEventType.QUEUE_LEASE_LOST,
                current_claim[0],
                status="lost",
                error_type=error_type,
                duration_ms=(time.perf_counter() - dispatch_started) * 1000,
            )

        current_task = asyncio.current_task()
        if current_task is not None:
            self._active.add(current_task)

        stop_heartbeat = asyncio.Event()
        claim_lost = asyncio.Event()
        interval = self.queue_lease_seconds / 3

        async def heartbeat() -> None:
            while True:
                try:
                    await asyncio.wait_for(stop_heartbeat.wait(), timeout=interval)
                    return
                except TimeoutError:
                    pass
                try:
                    renewed = await asyncio.to_thread(
                        self.queue.renew, current_claim[0], self.queue_lease_seconds
                    )
                except Exception as exc:
                    claim_lost.set()
                    report_queue_lease_loss(type(exc).__name__)
                    return
                if renewed is None:
                    claim_lost.set()
                    report_queue_lease_loss()
                    return
                current_claim[0] = renewed

        def ensure_claim() -> None:
            if claim_lost.is_set():
                report_queue_lease_loss()
                raise RunGuardRejected(
                    f"dispatcher lost queue claim: {task.run_id}"
                )

        heartbeat_task = asyncio.create_task(
            heartbeat(), name=f"async-queue-lease-{task.run_id}"
        )
        try:
            ensure_claim()
            await asyncio.to_thread(check_intervention)
            state = await asyncio.to_thread(
                self.agent.checkpoint_store.load, task.run_id
            )
            if state is None:
                ensure_claim()
                try:
                    await asyncio.to_thread(
                        self.agent.initialize_run,
                        task.user_input,
                        run_id=task.run_id,
                    )
                except CheckpointLeaseRejected as exc:
                    # An existing worker owns the run before its initial checkpoint
                    # exists. Treat this as contention, not a permanent task failure.
                    raise WorkerLeaseUnavailable(
                        f"run is already leased: {task.run_id}"
                    ) from exc
                state = await asyncio.to_thread(
                    self.agent.checkpoint_store.load, task.run_id
                )
            else:
                original_input = next(
                    (
                        message.content
                        for message in state.messages
                        if message.role == "user"
                    ),
                    None,
                )
                if original_input != task.user_input:
                    dead = await asyncio.to_thread(
                        self.queue.dead_letter,
                        current_claim[0],
                        "queue payload does not match the existing Agent checkpoint",
                    )
                    self._emit(
                        DispatchEventType.DEAD_LETTERED,
                        dead,
                        status="dead",
                        error_type="CheckpointPayloadConflict",
                        duration_ms=(time.perf_counter() - dispatch_started) * 1000,
                    )
                    return AsyncDispatchResult(dead, error=dead.last_error)

            ensure_claim()
            if state is not None and state.status == RunStatus.COMPLETED:
                result = AgentRunResult(
                    run_id=task.run_id,
                    output=state.output or "",
                    turns=state.current_turn,
                    tool_calls=state.tool_call_count,
                )
                completed = await asyncio.to_thread(
                    self.queue.complete, current_claim[0]
                )
                self._emit(
                    DispatchEventType.DISPATCH_COMPLETED,
                    completed,
                    status="completed",
                    duration_ms=(time.perf_counter() - dispatch_started) * 1000,
                )
                return AsyncDispatchResult(completed, result)
            if state is not None and state.status == RunStatus.FAILED:
                dead = await asyncio.to_thread(
                    self.queue.dead_letter,
                    current_claim[0],
                    "Agent checkpoint is FAILED; manual review is required",
                )
                self._emit(
                    DispatchEventType.DEAD_LETTERED,
                    dead,
                    status="dead",
                    error_type="CheckpointFailed",
                    duration_ms=(time.perf_counter() - dispatch_started) * 1000,
                )
                return AsyncDispatchResult(dead, error=dead.last_error)
            if state is not None and state.status != RunStatus.RUNNING:
                dead = await asyncio.to_thread(
                    self.queue.dead_letter,
                    current_claim[0],
                    f"unsupported checkpoint status: {state.status.value}",
                )
                self._emit(
                    DispatchEventType.DEAD_LETTERED,
                    dead,
                    status="dead",
                    error_type="UnsupportedCheckpointStatus",
                    duration_ms=(time.perf_counter() - dispatch_started) * 1000,
                )
                return AsyncDispatchResult(dead, error=dead.last_error)

            if intervention_queue is None:
                result = await self.worker.resume(task.run_id, run_guard=ensure_claim)
            else:
                result = await self.worker.resume(
                    task.run_id, run_guard=ensure_claim,
                    run_control=RunControl(before_step=check_intervention),
                )
            ensure_claim()
            completed = await asyncio.to_thread(
                self.queue.complete, current_claim[0]
            )
            self._emit(
                DispatchEventType.DISPATCH_COMPLETED,
                completed,
                status="completed",
                duration_ms=(time.perf_counter() - dispatch_started) * 1000,
            )
            return AsyncDispatchResult(completed, result)
        except _InterventionPaused:
            assert intervention_queue is not None
            try:
                parked = await asyncio.to_thread(intervention_queue.park, current_claim[0])
            except QueueLeaseLost:
                report_queue_lease_loss()
                current = await asyncio.to_thread(self.queue.load, task.run_id)
                return AsyncDispatchResult(
                    current or task, error="queue claim expired before pause"
                )
            if parked.last_error == "RunCancelledError":
                self._emit(DispatchEventType.INTERVENTION_CANCELLED, parked, status="cancelled")
                return AsyncDispatchResult(parked)
            self._emit(DispatchEventType.INTERVENTION_PAUSED, parked, status="paused")
            return AsyncDispatchResult(parked, paused=True)
        except (WorkerLeaseUnavailable, WorkerLeaseLost) as exc:
            event_type = (
                DispatchEventType.RUN_LEASE_CONTENTION
                if isinstance(exc, WorkerLeaseUnavailable)
                else DispatchEventType.RUN_LEASE_LOST
            )
            self._emit(
                event_type,
                current_claim[0],
                status="contended" if isinstance(exc, WorkerLeaseUnavailable) else "lost",
                error_type=type(exc).__name__,
                duration_ms=(time.perf_counter() - dispatch_started) * 1000,
            )
            try:
                retried = await asyncio.to_thread(
                    self.queue.retry,
                    current_claim[0],
                    f"{type(exc).__name__}: {exc}",
                    self.retry_delay_seconds,
                )
                self._emit(
                    DispatchEventType.RETRY_SCHEDULED,
                    retried,
                    status="pending",
                    error_type=type(exc).__name__,
                    duration_ms=(time.perf_counter() - dispatch_started) * 1000,
                )
                return AsyncDispatchResult(retried, error=retried.last_error)
            except QueueLeaseLost:
                report_queue_lease_loss()
                current = await asyncio.to_thread(self.queue.load, task.run_id)
                return AsyncDispatchResult(
                    current or task, error="queue claim expired before retry"
                )
        except RunGuardRejected as exc:
            report_queue_lease_loss()
            current = await asyncio.to_thread(self.queue.load, task.run_id)
            return AsyncDispatchResult(current or task, error=str(exc))
        except (ToolOutcomeUnknown, ToolExecutionPreviouslyFailed) as exc:
            try:
                dead = await asyncio.to_thread(
                    self.queue.dead_letter,
                    current_claim[0],
                    f"{type(exc).__name__}: {exc}",
                )
                self._emit(
                    DispatchEventType.DEAD_LETTERED,
                    dead,
                    status="dead",
                    error_type=type(exc).__name__,
                    duration_ms=(time.perf_counter() - dispatch_started) * 1000,
                )
                return AsyncDispatchResult(dead, error=dead.last_error)
            except QueueLeaseLost:
                report_queue_lease_loss()
                current = await asyncio.to_thread(self.queue.load, task.run_id)
                return AsyncDispatchResult(
                    current or task, error="queue claim expired before dead-lettering"
                )
        except QueueLeaseLost:
            report_queue_lease_loss()
            current = await asyncio.to_thread(self.queue.load, task.run_id)
            return AsyncDispatchResult(
                current or task, error="queue claim expired before finalization"
            )
        except Exception as exc:
            try:
                dead = await asyncio.to_thread(
                    self.queue.dead_letter,
                    current_claim[0],
                    f"{type(exc).__name__}: {exc}",
                )
                self._emit(
                    DispatchEventType.DEAD_LETTERED,
                    dead,
                    status="dead",
                    error_type=type(exc).__name__,
                    duration_ms=(time.perf_counter() - dispatch_started) * 1000,
                )
                return AsyncDispatchResult(dead, error=dead.last_error)
            except QueueLeaseLost:
                report_queue_lease_loss()
                current = await asyncio.to_thread(self.queue.load, task.run_id)
                return AsyncDispatchResult(
                    current or task, error="queue claim expired before dead-lettering"
                )
        finally:
            stop_heartbeat.set()
            await asyncio.shield(heartbeat_task)
            if current_task is not None:
                self._active.discard(current_task)

    async def run_forever(self, *, poll_interval: float = 0.5) -> None:
        """Poll until shutdown; active work is drained, not cancelled."""
        if not math.isfinite(poll_interval) or poll_interval <= 0:
            raise ValueError("poll_interval must be finite and positive")
        self._stop.clear()
        while not self._stop.is_set():
            outcome = await self.run_once()
            if outcome is None:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=poll_interval)
                except TimeoutError:
                    pass

    async def shutdown(self) -> None:
        """Stop future claims and wait for active dispatch work to drain."""
        self._emit(DispatchEventType.DRAINING, status="draining")
        self._stop.set()
        active = [task for task in self._active if task is not asyncio.current_task()]
        if active:
            await asyncio.gather(*(asyncio.shield(task) for task in active))
        self._emit(DispatchEventType.STOPPED, status="stopped")
