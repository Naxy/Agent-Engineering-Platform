from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from agent_engineering.agent import Agent
from agent_engineering.checkpoint import (
    InMemoryCheckpointStore,
    RunStatus,
    SQLiteCheckpointStore,
)
from agent_engineering.dispatcher import RunDispatcher
from agent_engineering.models import Message
from agent_engineering.queue import (
    InMemoryRunQueue,
    QueueTaskStatus,
    SQLiteRunQueue,
)
from agent_engineering.tools import ToolRegistry
from agent_engineering.worker import (
    AgentWorker,
    InMemoryWorkerLeaseStore,
    SQLiteWorkerLeaseStore,
)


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
    dispatcher, _, _, provider = build_dispatcher(tmp_path)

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
    dispatcher, _, worker, provider = build_dispatcher(tmp_path)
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

    dispatcher, _, _, _ = build_dispatcher(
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
        replace(
            state,
            status=RunStatus.COMPLETED,
            messages=state.messages + (Message(role="assistant", content="stored answer"),),
            current_turn=1,
            output="stored answer",
        )
    )
    assert completed.status == RunStatus.COMPLETED

    outcome = dispatcher.run_once()

    assert outcome is not None
    assert outcome.task.status == QueueTaskStatus.COMPLETED
    assert outcome.agent_result.output == "stored answer"
    assert provider.calls == 0


def test_dispatcher_shutdown_stops_new_claims(tmp_path: Any) -> None:
    dispatcher, _, _, provider = build_dispatcher(tmp_path)
    dispatcher.submit("Do not start", run_id="run-shutdown")

    dispatcher.shutdown()

    assert dispatcher.run_once() is None
    assert dispatcher.queue.load("run-shutdown").status == QueueTaskStatus.PENDING



def test_dispatcher_heartbeats_queue_claim_during_long_agent_run(tmp_path: Any) -> None:
    started = threading.Event()

    class SlowProvider:
        def complete(self, messages, tools=()):
            started.set()
            time.sleep(0.9)
            return Message(role="assistant", content="finished")

    database = tmp_path / "long-run.db"
    checkpoints = SQLiteCheckpointStore(database)
    agent = Agent(provider=SlowProvider(), tools=ToolRegistry(), checkpoint_store=checkpoints)
    queue = SQLiteRunQueue(database)
    worker_a = AgentWorker(
        agent,
        SQLiteWorkerLeaseStore(database),
        owner_id="worker-a",
        lease_seconds=2,
        heartbeat_interval=0.2,
    )
    dispatcher_a = RunDispatcher(
        queue=queue,
        agent=agent,
        worker=worker_a,
        owner_id="dispatcher-a",
        queue_lease_seconds=0.3,
        retry_delay_seconds=0,
    )
    worker_b = AgentWorker(
        agent,
        SQLiteWorkerLeaseStore(database),
        owner_id="worker-b",
        lease_seconds=2,
        heartbeat_interval=0.2,
    )
    dispatcher_b = RunDispatcher(
        queue=queue,
        agent=agent,
        worker=worker_b,
        owner_id="dispatcher-b",
        queue_lease_seconds=0.06,
        retry_delay_seconds=0,
    )
    dispatcher_a.submit("Long operation", run_id="run-long")

    outcomes = []
    thread = threading.Thread(target=lambda: outcomes.append(dispatcher_a.run_once()))
    thread.start()
    assert started.wait(timeout=1)
    time.sleep(0.45)

    # The original queue claim is still alive despite exceeding its initial TTL.
    # Use a lease comfortably above scheduler jitter while still exercising renewals.
    assert dispatcher_b.run_once() is None
    thread.join(timeout=2)

    assert not thread.is_alive()
    assert outcomes[0].task.status == QueueTaskStatus.COMPLETED



def test_dispatcher_dead_letters_payload_conflicting_with_checkpoint(
    tmp_path: Any,
) -> None:
    dispatcher, agent, _, provider = build_dispatcher(tmp_path)
    dispatcher.submit("new queue payload", run_id="run-conflict")
    agent.initialize_run("original checkpoint input", run_id="run-conflict")

    outcome = dispatcher.run_once()

    assert outcome is not None
    assert outcome.task.status == QueueTaskStatus.DEAD
    assert "does not match" in (outcome.error or "")
    assert provider.calls == 0



def test_dispatcher_stops_when_queue_claim_heartbeat_is_lost() -> None:
    started = threading.Event()

    class LosingQueue(InMemoryRunQueue):
        def renew(self, task, lease_seconds, *, now=None):
            return None

    class SlowProvider:
        def complete(self, messages, tools=()):
            started.set()
            time.sleep(0.12)
            return Message(role="assistant", content="provider finished")

    checkpoints = InMemoryCheckpointStore()
    agent = Agent(
        provider=SlowProvider(),
        tools=ToolRegistry(),
        checkpoint_store=checkpoints,
    )
    queue = LosingQueue()
    worker = AgentWorker(
        agent,
        InMemoryWorkerLeaseStore(),
        owner_id="worker-guard",
        lease_seconds=2,
        heartbeat_interval=0.2,
    )
    dispatcher = RunDispatcher(
        queue=queue,
        agent=agent,
        worker=worker,
        owner_id="dispatcher-guard",
        queue_lease_seconds=0.03,
        retry_delay_seconds=0,
    )
    dispatcher.submit("Guard the queue claim", run_id="run-queue-guard")

    outcomes = []
    thread = threading.Thread(target=lambda: outcomes.append(dispatcher.run_once()))
    thread.start()
    assert started.wait(timeout=1)
    thread.join(timeout=2)

    assert not thread.is_alive()
    assert outcomes[0] is not None
    assert "queue claim" in (outcomes[0].error or "")
    assert outcomes[0].task.status == QueueTaskStatus.CLAIMED
    saved = checkpoints.load("run-queue-guard")
    assert saved is not None
    assert saved.status == RunStatus.RUNNING
