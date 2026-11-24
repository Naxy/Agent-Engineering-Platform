"""Dispatcher that turns durable queue tasks into resumable Agent runs."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from uuid import uuid4

from agent_engineering.agent import Agent
from agent_engineering.checkpoint import RunStatus
from agent_engineering.execution import (
    ToolExecutionPreviouslyFailed,
    ToolOutcomeUnknown,
)
from agent_engineering.runtime import AgentRunResult
from agent_engineering.queue import QueueTask, QueueTaskStatus, RunQueue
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
        if queue_lease_seconds <= 0:
            raise ValueError("queue_lease_seconds must be positive")
        if retry_delay_seconds < 0:
            raise ValueError("retry_delay_seconds must not be negative")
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
        """Claim and execute one task; return None when no task is currently ready."""
        if self._stop.is_set():
            return None
        task = self.queue.claim(self.owner_id, self.queue_lease_seconds)
        if task is None:
            return None

        try:
            state = self.agent.checkpoint_store.load(task.run_id)
            if state is None:
                self.agent.initialize_run(task.user_input, run_id=task.run_id)
            elif state.status == RunStatus.COMPLETED:
                result = AgentRunResult(
                    run_id=task.run_id,
                    output=state.output or "",
                    turns=state.current_turn,
                    tool_calls=state.tool_call_count,
                )
                completed = self.queue.complete(task)
                return DispatchResult(completed, result)
            elif state.status == RunStatus.FAILED:
                dead = self.queue.dead_letter(
                    task, "Agent checkpoint is FAILED; manual review is required"
                )
                return DispatchResult(dead, error=dead.last_error)
            elif state.status != RunStatus.RUNNING:
                dead = self.queue.dead_letter(
                    task, f"unsupported checkpoint status: {state.status.value}"
                )
                return DispatchResult(dead, error=dead.last_error)

            result = self.worker.resume(task.run_id)
            completed = self.queue.complete(task)
            return DispatchResult(completed, result)
        except (WorkerLeaseUnavailable, WorkerLeaseLost) as exc:
            retried = self.queue.retry(
                task, f"{type(exc).__name__}: {exc}", self.retry_delay_seconds
            )
            return DispatchResult(retried, error=retried.last_error)
        except (ToolOutcomeUnknown, ToolExecutionPreviouslyFailed) as exc:
            dead = self.queue.dead_letter(task, f"{type(exc).__name__}: {exc}")
            return DispatchResult(dead, error=dead.last_error)
        except Exception as exc:
            # Do not automatically retry arbitrary Agent/provider/tool errors:
            # Agent may have persisted FAILED, or an external side effect may be uncertain.
            dead = self.queue.dead_letter(task, f"{type(exc).__name__}: {exc}")
            return DispatchResult(dead, error=dead.last_error)

    def run_forever(self, *, poll_interval: float = 0.5) -> None:
        """Poll until shutdown; shutdown stops new claims but does not interrupt a run."""
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        self._stop.clear()
        while not self._stop.is_set():
            outcome = self.run_once()
            if outcome is None:
                self._stop.wait(poll_interval)

    def shutdown(self) -> None:
        """Request graceful shutdown after the current synchronous run finishes."""
        self._stop.set()
