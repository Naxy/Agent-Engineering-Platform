from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agent_engineering.agent import Agent
from agent_engineering.checkpoint import InMemoryCheckpointStore, SQLiteCheckpointStore
from agent_engineering.dispatcher import RunDispatcher
from agent_engineering.models import Message
from agent_engineering.queue import QueueTaskStatus, SQLiteRunQueue
from agent_engineering.tools import ToolRegistry
from agent_engineering.worker import AgentWorker, InMemoryWorkerLeaseStore, SQLiteWorkerLeaseStore


class FinalAnswerProvider:
    def __init__(self) -> None:
        self.calls = 0

    def complete(
        self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
    ) -> Message:
        self.calls += 1
        return Message(role="assistant", content="queued answer")


def build_dispatcher(tmp_path: Any, *, provider: Any | None = None):
    database = tmp_path / "dispatcher.db"
    selected_provider = provider or FinalAnswerProvider()
    checkpoints = SQLiteCheckpointStore(database)
    agent = Agent(
        provider=selected_provider,
        tools=ToolRegistry(),
        checkpoint_store=checkpoints,
    )
    worker = AgentWorker(
        agent,
        SQLiteWorkerLeaseStore(database),
        owner_id="agent-worker",
        lease_seconds=2,
        heartbeat_interval=0.2,
    )
    dispatcher = RunDispatcher(
        queue=SQLiteRunQueue(database),
        agent=agent,
        worker=worker,
        owner_id="dispatcher-1",
        queue_lease_seconds=5,
        retry_delay_seconds=0,
    )
    return dispatcher, agent, worker, selected_provider


def test_dispatcher_submits_and_executes_persistent_run(tmp_path: Any) -> None:
    dispatcher, agent, worker, provider = build_dispatcher(tmp_path)

    submitted = dispatcher.submit("Please answer", run_id="run-dispatch")
    assert submitted.status == QueueTaskStatus.PENDING

    outcome = dispatcher.run_once()

    assert outcome is not None
    assert outcome.task.status == QueueTaskStatus.COMPLETED
    assert outcome.agent_result is not None
    assert outcome.agent_result.output == "queued answer"
    assert outcome.agent_result.run_id == "run-dispatch"
    assert provider.calls == 1
    assert dispatcher.queue.load("run-dispatch").status == QueueTaskStatus.COMPLETED


def test_dispatcher_retries_when_worker_lease_is_temporarily_unavailable(
    tmp_path: Any,
) -> None:
    dispatcher, agent, worker, provider = build_dispatcher(tmp_path)
    dispatcher.submit("Retry me", run_id="run-busy")

    held = worker.lease_store.acquire("run-busy", "other-worker", 10)
    assert held is not None

    first = dispatcher.run_once()
    assert first is not None
    assert first.task.status == QueueTaskStatus.PENDING
    assert "WorkerLeaseUnavailable" in (first.error or "")
    assert provider.calls == 0

    assert worker.lease_store.release(held)
    second = dispatcher.run_once()
    assert second is not None
    assert second.task.status == QueueTaskStatus.COMPLETED
    assert provider.calls == 1


def test_dispatcher_sends_failed_agent_run_to_dead_letter_queue(tmp_path: Any) -> None:
    class BrokenProvider:
        def complete(self, messages, tools=()):
            raise RuntimeError("provider unavailable")

    dispatcher, agent, worker, provider = build_dispatcher(
        tmp_path, provider=BrokenProvider()
    )
    dispatcher.submit("This will fail", run_id="run-dead")

    outcome = dispatcher.run_once()

    assert outcome is not None
    assert outcome.task.status == QueueTaskStatus.DEAD
    assert "RuntimeError" in (outcome.error or "")
    assert dispatcher.queue.list_dead_letters()[0].run_id == "run-dead"


def test_dispatcher_completes_queue_from_already_completed_checkpoint(
    tmp_path: Any,
) -> None:
    dispatcher, agent, worker, provider = build_dispatcher(tmp_path)
    dispatcher.submit("Already completed", run_id="run-checkpoint-done")
    agent.initialize_run("Already completed", run_id="run-checkpoint-done")
    state = agent.checkpoint_store.load("run-checkpoint-done")
    completed = agent.checkpoint_store.save(
        type(state)(
            run_id=state.run_id,
            status=__import__("agent_engineering.checkpoint", fromlist=["RunStatus"]).RunStatus.COMPLETED,
            messages=state.messages + (Message(role="assistant", content="stored answer"),),
            current_turn=1,
            output="stored answer",
            version=state.version,
        )
    )

    outcome = dispatcher.run_once()

    assert outcome is not None
    assert outcome.task.status == QueueTaskStatus.COMPLETED
    assert outcome.agent_result.output == "stored answer"
    assert provider.calls == 0


def test_dispatcher_shutdown_stops_new_claims(tmp_path: Any) -> None:
    dispatcher, agent, worker, provider = build_dispatcher(tmp_path)
    dispatcher.submit("Do not start", run_id="run-shutdown")

    dispatcher.shutdown()

    assert dispatcher.run_once() is None
    assert dispatcher.queue.load("run-shutdown").status == QueueTaskStatus.PENDING
