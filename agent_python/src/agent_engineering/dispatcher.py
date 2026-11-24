"""Dispatcher that turns durable queue tasks into resumable Agent runs."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from uuid import uuid4

from agent_engineering.agent import Agent
from agent_engineering.checkpoint import RunStatus
from agent_engineering.execution import (
    ToolExecutionPreviouslyFailed,
    ToolOutcomeUnknown,
)
from agent_engineering.queue import (
    QueueLeaseLost,
    QueueTask,
    RunQueue,
)
from agent_engineering.runtime import AgentRunResult
from agent_engineering.worker import (
    AgentWorker,
    WorkerLeaseLost,
    WorkerLeaseUnavailable,
)


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """Outcome of one queue claim attempt."""

    task: QueueTask
    agent_result: AgentRunResult | None = None
    error: str | None = None


class RunDispatcher:
    """Submit tasks and dispatch them to an AgentWorker one at a time."""

    def __init__(
        self,
        *,
        queue: RunQueue,
        agent: Agent,
        worker: AgentWorker,
        owner_id: str,
        queue_lease_seconds: float = 60.0,
        retry_delay_seconds: float = 2.0,
    ) -> None:
        if not math.isfinite(queue_lease_seconds) or queue_lease_seconds <= 0:
            raise ValueError("queue_lease_seconds must be finite and positive")
        if not math.isfinite(retry_delay_seconds) or retry_delay_seconds < 0:
            raise ValueError("retry_delay_seconds must be finite and not negative")
        if agent.checkpoint_store is None:
            raise ValueError("dispatcher Agent requires a checkpoint_store")
        if worker.agent is not agent:
            raise ValueError("worker must wrap the dispatcher's Agent instance")
        self.queue = queue
        self.agent = agent
        self.worker = worker
        self.owner_id = owner_id
        self.queue_lease_seconds = queue_lease_seconds
        self.retry_delay_seconds = retry_delay_seconds
        self._stop = threading.Event()

    def submit(
        self, user_input: str, *, run_id: str | None = None, max_attempts: int = 3
    ) -> QueueTask:
        """Persist a task and return its stable run identifier."""
        identifier = run_id or str(uuid4())
        return self.queue.submit(identifier, user_input, max_attempts=max_attempts)

    def run_once(self) -> DispatchResult | None:
        """Claim and execute one task while heartbeating its queue visibility lease."""
        if self._stop.is_set():
            return None
        task = self.queue.claim(self.owner_id, self.queue_lease_seconds)
        if task is None:
            return None

        stop_heartbeat = threading.Event()
        claim_lost = threading.Event()
        interval = self.queue_lease_seconds / 3

        def heartbeat() -> None:
            while not stop_heartbeat.wait(interval):
                try:
                    renewed = self.queue.renew(task, self.queue_lease_seconds)
                except Exception:
                    claim_lost.set()
                    return
                if renewed is None:
                    claim_lost.set()
                    return

        def ensure_claim() -> None:
            if claim_lost.is_set():
                raise QueueLeaseLost(f"dispatcher lost queue claim: {task.run_id}")

        heartbeat_thread = threading.Thread(
            target=heartbeat,
            name=f"agent-queue-{task.run_id}",
            daemon=True,
        )
        heartbeat_thread.start()
        try:
            ensure_claim()
            state = self.agent.checkpoint_store.load(task.run_id)
            if state is None:
                self.agent.initialize_run(task.user_input, run_id=task.run_id)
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
                    dead = self.queue.dead_letter(
                        task, "queue payload does not match the existing Agent checkpoint"
                    )
                    return DispatchResult(dead, error=dead.last_error)
            if state is not None and state.status == RunStatus.COMPLETED:
                result = AgentRunResult(
                    run_id=task.run_id,
                    output=state.output or "",
                    turns=state.current_turn,
                    tool_calls=state.tool_call_count,
                )
                ensure_claim()
                completed = self.queue.complete(task)
                return DispatchResult(completed, result)
            elif state is not None and state.status == RunStatus.FAILED:
                dead = self.queue.dead_letter(
                    task, "Agent checkpoint is FAILED; manual review is required"
                )
                return DispatchResult(dead, error=dead.last_error)
            elif state is not None and state.status != RunStatus.RUNNING:
                dead = self.queue.dead_letter(
                    task, f"unsupported checkpoint status: {state.status.value}"
                )
                return DispatchResult(dead, error=dead.last_error)

            result = self.worker.resume(task.run_id, run_guard=ensure_claim)
            ensure_claim()
            completed = self.queue.complete(task)
            return DispatchResult(completed, result)
        except QueueLeaseLost as exc:
            current = self.queue.load(task.run_id)
            return DispatchResult(current or task, error=str(exc))
        except (WorkerLeaseUnavailable, WorkerLeaseLost) as exc:
            try:
                retried = self.queue.retry(
                    task, f"{type(exc).__name__}: {exc}", self.retry_delay_seconds
                )
                return DispatchResult(retried, error=retried.last_error)
            except QueueLeaseLost:
                current = self.queue.load(task.run_id)
                return DispatchResult(current or task, error="queue claim expired before retry")
        except (ToolOutcomeUnknown, ToolExecutionPreviouslyFailed) as exc:
            try:
                dead = self.queue.dead_letter(task, f"{type(exc).__name__}: {exc}")
                return DispatchResult(dead, error=dead.last_error)
            except QueueLeaseLost:
                current = self.queue.load(task.run_id)
                return DispatchResult(
                    current or task, error="queue claim expired before dead-lettering"
                )
        except Exception as exc:
            # Do not automatically retry arbitrary Agent/provider/tool errors:
            # Agent may have persisted FAILED, or an external side effect may be uncertain.
            try:
                dead = self.queue.dead_letter(task, f"{type(exc).__name__}: {exc}")
                return DispatchResult(dead, error=dead.last_error)
            except QueueLeaseLost:
                current = self.queue.load(task.run_id)
                return DispatchResult(
                    current or task, error="queue claim expired before dead-lettering"
                )
        finally:
            stop_heartbeat.set()
            heartbeat_thread.join(timeout=max(1.0, interval * 2))

    def run_forever(self, *, poll_interval: float = 0.5) -> None:
        """Poll until shutdown; shutdown stops new claims but does not interrupt a run."""
        if not math.isfinite(poll_interval) or poll_interval <= 0:
            raise ValueError("poll_interval must be finite and positive")
        self._stop.clear()
        while not self._stop.is_set():
            outcome = self.run_once()
            if outcome is None:
                self._stop.wait(poll_interval)

    def shutdown(self) -> None:
        """Request graceful shutdown after the current synchronous run finishes."""
        self._stop.set()
