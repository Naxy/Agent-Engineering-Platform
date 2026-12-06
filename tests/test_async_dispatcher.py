from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_engineering.async_agent import AsyncAgent
from agent_engineering.async_dispatcher import AsyncRunDispatcher
from agent_engineering.async_tools import AsyncFunctionTool, AsyncToolRegistry
from agent_engineering.checkpoint import (
    AgentRunState,
    RunStatus,
    SQLiteFencedCheckpointStore,
)
from agent_engineering.dispatch_events import DispatchEventType
from agent_engineering.execution import SQLiteExecutionLedger
from agent_engineering.models import Message, ToolCall
from agent_engineering.queue import InterventionConflict, QueueTaskStatus, SQLiteRunQueue
from agent_engineering.worker import (
    AsyncAgentWorker,
    SQLiteWorkerLeaseStore,
)


class AsyncFinalProvider:
    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, messages, tools=()):
        self.calls += 1
        await asyncio.sleep(0)
        return Message(role="assistant", content="async queued answer")


def build_dispatcher(
    database: Path,
    provider: Any | None = None,
    execution_ledger: Any | None = None,
    event_handler: Any | None = None,
    metrics_recorder: Any | None = None,
    enable_interventions: bool = False,
):
    selected_provider = provider or AsyncFinalProvider()
    checkpoints = SQLiteFencedCheckpointStore(database)
    agent = AsyncAgent(
        provider=selected_provider,
        tools=AsyncToolRegistry(),
        checkpoint_store=checkpoints,
        execution_ledger=execution_ledger,
    )
    worker = AsyncAgentWorker(
        agent,
        SQLiteWorkerLeaseStore(database),
        owner_id="async-agent-worker",
        lease_seconds=2,
        heartbeat_interval=0.2,
    )
    dispatcher = AsyncRunDispatcher(
        queue=SQLiteRunQueue(database),
        agent=agent,
        worker=worker,
        owner_id="async-dispatcher",
        queue_lease_seconds=2,
        retry_delay_seconds=0,
        event_handler=event_handler,
        metrics_recorder=metrics_recorder,
        enable_interventions=enable_interventions,
    )
    return dispatcher, agent, worker, selected_provider


def test_pause_in_flight_then_resume_from_checkpoint_after_restart(tmp_path: Path) -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        class BlockingProvider(AsyncFinalProvider):
            async def complete(self, messages, tools=()):
                started.set()
                await release.wait()
                return await super().complete(messages, tools)

        database = tmp_path / "paused.db"
        events = []
        dispatcher, agent, _, provider = build_dispatcher(
            database, BlockingProvider(), event_handler=events.append, enable_interventions=True,
        )
        await dispatcher.submit("answer", run_id="run", max_attempts=1)
        running = asyncio.create_task(dispatcher.run_once())
        await asyncio.wait_for(started.wait(), timeout=3)
        operator = SQLiteRunQueue(database)
        request = operator.request_pause("run", "hold", actor="operator", reason="review")
        with pytest.raises(InterventionConflict, match="live lease"):
            operator.decide_intervention("run", "hold", actor="reviewer", approved=True)
        release.set()
        paused = await asyncio.wait_for(running, timeout=3)
        assert paused is not None and paused.paused and paused.task.attempts == 0
        assert events[-1].event_type == DispatchEventType.INTERVENTION_PAUSED
        assert agent.checkpoint_store.load("run").status == RunStatus.RUNNING
        assert await dispatcher.run_once() is None

        restarted, _, _, fresh_provider = build_dispatcher(database, enable_interventions=True)
        assert restarted.queue.active_intervention("run") == request
        decision = operator.decide_intervention("run", "hold", actor="reviewer", approved=True)
        result = await restarted.run_once()
        assert result.agent_result.output == "async queued answer"
        assert result.task.status == QueueTaskStatus.COMPLETED
        assert provider.calls == 1 and fresh_provider.calls == 0
        assert operator.decide_intervention(
            "run", "hold", actor="reviewer", approved=True,
        ) == decision
        assert await restarted.run_once() is None

    asyncio.run(scenario())


def test_approved_redrive_preserves_durable_checkpoint(tmp_path: Path) -> None:
    async def scenario() -> None:
        database = tmp_path / "redrive.db"
        dispatcher, agent, _, provider = build_dispatcher(database, enable_interventions=True)
        dispatcher.queue.submit("resume me", "resume me", max_attempts=1, now=1)
        agent.initialize_run("resume me", run_id="resume me")
        abandoned = dispatcher.queue.claim("stale-worker", 1, now=1)
        assert abandoned is not None
        assert await dispatcher.run_once() is None
        assert dispatcher.queue.load("resume me").status == QueueTaskStatus.DEAD
        dispatcher.queue.request_recovery(
            "resume me", "retry", actor="operator", reason="worker recovered",
        )
        assert await dispatcher.run_once() is None
        dispatcher.queue.decide_intervention("resume me", "retry", actor="reviewer", approved=True)
        result = await dispatcher.run_once()
        assert result.task.status == QueueTaskStatus.COMPLETED
        assert result.task.lease_token > abandoned.lease_token
        assert provider.calls == 1

    asyncio.run(scenario())


def test_pause_during_tool_preserves_completed_effect_on_resume(tmp_path: Path) -> None:
    async def scenario() -> None:
        database = tmp_path / "tool-pause.db"
        entered = asyncio.Event()
        unblock = asyncio.Event()
        effects = []

        class ToolProvider(AsyncFinalProvider):
            async def complete(self, messages, tools=()):
                if messages[-1].role == "user":
                    return Message("assistant", tool_calls=(ToolCall("effect-1", "write", {}),))
                assert messages[-1].role == "tool"
                return await super().complete(messages, tools)

        async def write():
            entered.set()
            await unblock.wait()
            effects.append("write")
            return "saved"

        dispatcher, agent, _, _ = build_dispatcher(
            database, ToolProvider(), SQLiteExecutionLedger(database), enable_interventions=True,
        )
        agent.tools.register(AsyncFunctionTool(
            name="write", description="Record an effect", parameters={"type": "object"},
            handler=write,
        ))
        await dispatcher.submit("write", run_id="tool-run")
        running = asyncio.create_task(dispatcher.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3)
        dispatcher.queue.request_pause("tool-run", "hold", actor="operator", reason="review")
        unblock.set()
        paused = await asyncio.wait_for(running, timeout=3)
        assert paused.paused
        assert agent.checkpoint_store.load("tool-run").messages[-1].role == "tool"
        dispatcher.queue.decide_intervention("tool-run", "hold", actor="reviewer", approved=True)

        restarted, _, _, _ = build_dispatcher(
            database, ToolProvider(), SQLiteExecutionLedger(database), enable_interventions=True,
        )
        result = await restarted.run_once()
        assert result.agent_result.tool_calls == 1
        assert effects == ["write"]

    asyncio.run(scenario())


def test_async_dispatcher_submits_and_executes_durable_run(tmp_path: Path) -> None:
    async def scenario() -> None:
        dispatcher, agent, _, provider = build_dispatcher(tmp_path / "dispatch.db")
        submitted = await dispatcher.submit("Please answer", run_id="async-dispatch")
        assert submitted.status == QueueTaskStatus.PENDING

        outcome = await dispatcher.run_once()

        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.COMPLETED
        assert outcome.agent_result is not None
        assert outcome.agent_result.output == "async queued answer"
        assert outcome.agent_result.run_id == "async-dispatch"
        assert provider.calls == 1
        state = agent.checkpoint_store.load("async-dispatch")
        assert state is not None and state.status == RunStatus.COMPLETED
        completed = await asyncio.to_thread(dispatcher.queue.load, "async-dispatch")
        assert completed is not None
        assert completed.status == QueueTaskStatus.COMPLETED

    asyncio.run(scenario())


def test_async_dispatcher_retries_when_run_lease_is_busy(tmp_path: Path) -> None:
    async def scenario() -> None:
        events = []
        dispatcher, _, worker, provider = build_dispatcher(
            tmp_path / "busy.db", event_handler=events.append
        )
        await dispatcher.submit("Retry me", run_id="async-busy")
        held = await asyncio.to_thread(
            worker.lease_store.acquire, "async-busy", "other-worker", 10
        )
        assert held is not None

        first = await dispatcher.run_once()
        assert first is not None
        assert first.task.status == QueueTaskStatus.PENDING
        assert "WorkerLeaseUnavailable" in (first.error or "")
        assert [event.event_type for event in events][-2:] == [
            DispatchEventType.RUN_LEASE_CONTENTION,
            DispatchEventType.RETRY_SCHEDULED,
        ]
        assert provider.calls == 0

        await asyncio.to_thread(worker.lease_store.release, held)
        second = await dispatcher.run_once()
        assert second is not None
        assert second.task.status == QueueTaskStatus.COMPLETED
        assert provider.calls == 1

    asyncio.run(scenario())


def test_async_dispatcher_dead_letters_unknown_tool_outcome(tmp_path: Path) -> None:
    from agent_engineering.execution import (
        SQLiteExecutionLedger,
        ToolExecutionContext,
        ToolExecutionRecord,
        ToolExecutionStatus,
    )

    async def scenario() -> None:
        database = tmp_path / "unknown.db"
        provider = AsyncFinalProvider()
        events = []
        dispatcher, agent, _, _ = build_dispatcher(
            database,
            provider,
            execution_ledger=SQLiteExecutionLedger(database),
            event_handler=events.append,
        )
        await dispatcher.submit("Resume pending tool", run_id="async-unknown")
        agent.initialize_run("Resume pending tool", run_id="async-unknown")
        ledger = agent.execution_ledger
        ledger.start(
            ToolExecutionRecord(
                run_id="async-unknown",
                tool_call_id="call-unknown",
                idempotency_key=ToolExecutionContext.create(
                    "async-unknown", "call-unknown"
                ).idempotency_key,
                tool_name="side_effect",
                status=ToolExecutionStatus.RUNNING,
            )
        )
        from agent_engineering.models import ToolCall

        state = agent.checkpoint_store.load("async-unknown")
        assert state is not None
        lease_store = SQLiteWorkerLeaseStore(database)
        lease = await asyncio.to_thread(
            lease_store.acquire, "async-unknown", "test-fixture", 10
        )
        assert lease is not None
        updated = replace(
            state,
            messages=state.messages
            + (
                Message(
                    role="assistant",
                    content=None,
                    tool_calls=(
                        ToolCall(
                            id="call-unknown", name="side_effect", arguments={}
                        ),
                    ),
                ),
            ),
        )
        await asyncio.to_thread(
            agent.checkpoint_store.save_fenced, updated, lease
        )
        await asyncio.to_thread(lease_store.release, lease)

        outcome = await dispatcher.run_once()
        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.DEAD
        assert "ToolOutcomeUnknown" in (outcome.error or "")
        assert events[-1].event_type == DispatchEventType.DEAD_LETTERED
        assert events[-1].error_type == "ToolOutcomeUnknown"
        assert provider.calls == 0

    asyncio.run(scenario())


def test_async_dispatcher_shutdown_stops_future_claims(tmp_path: Path) -> None:
    async def scenario() -> None:
        dispatcher, _, _, provider = build_dispatcher(tmp_path / "shutdown.db")
        await dispatcher.submit("Do not start", run_id="async-shutdown")
        await dispatcher.shutdown()

        assert await dispatcher.run_once() is None
        pending = await asyncio.to_thread(dispatcher.queue.load, "async-shutdown")
        assert pending is not None
        assert pending.status == QueueTaskStatus.PENDING
        assert provider.calls == 0

    asyncio.run(scenario())


def test_async_dispatcher_shutdown_drains_active_run(tmp_path: Path) -> None:
    async def scenario() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()

        class BlockingProvider:
            async def complete(self, messages, tools=()):
                entered.set()
                await release.wait()
                return Message(role="assistant", content="drained")

        dispatcher, _, _, _ = build_dispatcher(
            tmp_path / "drain.db", BlockingProvider()
        )
        await dispatcher.submit("Drain me", run_id="async-drain")
        dispatch_task = asyncio.create_task(dispatcher.run_once())
        await entered.wait()
        shutdown_task = asyncio.create_task(dispatcher.shutdown())
        await asyncio.sleep(0)
        assert not shutdown_task.done()
        release.set()
        outcome = await dispatch_task
        await shutdown_task
        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.COMPLETED

    asyncio.run(scenario())


def test_async_dispatcher_reconciles_completed_checkpoint_after_queue_claim_expiry(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        database = tmp_path / "reconcile.db"
        dispatcher, agent, _, provider = build_dispatcher(database)
        await dispatcher.submit("Already completed", run_id="async-reconcile")
        old_claim = await asyncio.to_thread(
            dispatcher.queue.claim, "crashed-dispatcher", 0.01
        )
        assert old_claim is not None
        agent.checkpoint_store.save(
            AgentRunState(
                run_id="async-reconcile",
                status=RunStatus.COMPLETED,
                messages=(
                    Message(role="system", content="system"),
                    Message(role="user", content="Already completed"),
                    Message(role="assistant", content="recovered output"),
                ),
                current_turn=2,
                output="recovered output",
            )
        )

        await asyncio.sleep(0.02)
        outcome = await dispatcher.run_once()

        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.COMPLETED
        assert outcome.agent_result is not None
        assert outcome.agent_result.output == "recovered output"
        assert provider.calls == 0
        assert dispatcher.queue.load("async-reconcile").status == QueueTaskStatus.COMPLETED

    asyncio.run(scenario())


def test_async_dispatcher_heartbeat_prevents_competing_claim_during_slow_run(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()
        database = tmp_path / "competing-dispatchers.db"

        class BlockingProvider:
            def __init__(self) -> None:
                self.calls = 0

            async def complete(self, messages, tools=()):
                self.calls += 1
                entered.set()
                await release.wait()
                return Message(role="assistant", content="single execution")

        provider = BlockingProvider()
        first, _, _, _ = build_dispatcher(database, provider)
        second_agent = AsyncAgent(
            provider=provider,
            tools=AsyncToolRegistry(),
            checkpoint_store=SQLiteFencedCheckpointStore(database),
        )
        second_worker = AsyncAgentWorker(
            second_agent,
            SQLiteWorkerLeaseStore(database),
            owner_id="second-worker",
            lease_seconds=1,
            heartbeat_interval=0.1,
        )
        second = AsyncRunDispatcher(
            queue=SQLiteRunQueue(database),
            agent=second_agent,
            worker=second_worker,
            owner_id="second-dispatcher",
            queue_lease_seconds=0.3,
            retry_delay_seconds=0,
        )
        first.queue_lease_seconds = 0.3
        first.worker.lease_seconds = 1
        first.worker.heartbeat_interval = 0.1
        await first.submit("Competing run", run_id="async-compete")

        first_task = asyncio.create_task(first.run_once())
        await entered.wait()
        await asyncio.sleep(0.45)
        second_outcome = await second.run_once()
        assert second_outcome is None
        assert provider.calls == 1

        release.set()
        first_outcome = await first_task
        assert first_outcome is not None
        assert first_outcome.task.status == QueueTaskStatus.COMPLETED
        assert provider.calls == 1

    asyncio.run(scenario())


def test_async_dispatcher_does_not_commit_after_queue_lease_loss(
    tmp_path: Path,
) -> None:
    import threading

    async def scenario() -> None:
        database = tmp_path / "lost-queue-lease.db"
        provider_entered = asyncio.Event()
        release_provider = asyncio.Event()
        renew_attempted = threading.Event()

        class BlockingProvider:
            async def complete(self, messages, tools=()):
                provider_entered.set()
                await release_provider.wait()
                return Message(role="assistant", content="stale result")

        class LosingRenewQueue(SQLiteRunQueue):
            def renew(self, task, lease_seconds, *, now=None):
                renew_attempted.set()
                return None

        events = []
        dispatcher, agent, _, _ = build_dispatcher(
            database, BlockingProvider(), event_handler=events.append
        )
        queue = LosingRenewQueue(database)
        dispatcher.queue = queue
        dispatcher.queue_lease_seconds = 0.3
        await dispatcher.submit("Lease may be lost", run_id="async-lost-queue")

        dispatch_task = asyncio.create_task(dispatcher.run_once())
        await provider_entered.wait()
        assert await asyncio.to_thread(renew_attempted.wait, 1)
        release_provider.set()

        outcome = await dispatch_task
        state = await asyncio.to_thread(
            agent.checkpoint_store.load, "async-lost-queue"
        )
        task = await asyncio.to_thread(queue.load, "async-lost-queue")

        assert outcome is not None
        assert "lost queue claim" in (outcome.error or "")
        assert any(
            event.event_type == DispatchEventType.QUEUE_LEASE_LOST
            for event in events
        )
        assert task is not None and task.status == QueueTaskStatus.CLAIMED
        assert state is not None and state.status == RunStatus.RUNNING
        assert [message.role for message in state.messages] == ["system", "user"]

    asyncio.run(scenario())


def test_async_dispatcher_emits_metadata_only_lifecycle_events(tmp_path: Path) -> None:
    async def scenario() -> None:
        events = []
        dispatcher, _, _, _ = build_dispatcher(
            tmp_path / "dispatch-events.db",
            event_handler=events.append,
        )
        await dispatcher.submit("private task payload", run_id="event-run")
        outcome = await dispatcher.run_once()
        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.COMPLETED

        await dispatcher.shutdown()

        assert [event.event_type for event in events] == [
            DispatchEventType.CLAIM_ACQUIRED,
            DispatchEventType.DISPATCH_STARTED,
            DispatchEventType.DISPATCH_COMPLETED,
            DispatchEventType.DRAINING,
            DispatchEventType.STOPPED,
        ]
        dispatch_events = events[:3]
        assert all(event.run_id == "event-run" for event in dispatch_events)
        assert all(event.dispatcher_id == "async-dispatcher" for event in dispatch_events)
        assert all(event.worker_id == "async-agent-worker" for event in dispatch_events)
        assert all(event.queue_lease_token == 1 for event in dispatch_events)
        assert events[2].status == "completed"
        assert events[2].duration_ms is not None
        assert all(not hasattr(event, "user_input") for event in events)

    asyncio.run(scenario())


def test_async_dispatcher_telemetry_callback_failure_does_not_change_execution(
    tmp_path: Path,
) -> None:
    def broken_handler(_event) -> None:
        raise RuntimeError("telemetry backend unavailable")

    async def scenario() -> None:
        dispatcher, agent, _, provider = build_dispatcher(
            tmp_path / "broken-events.db",
            event_handler=broken_handler,
        )
        await dispatcher.submit("Still execute", run_id="event-handler-failure")
        outcome = await dispatcher.run_once()

        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.COMPLETED
        assert outcome.agent_result is not None
        assert outcome.agent_result.output == "async queued answer"
        assert provider.calls == 1
        checkpoint = await asyncio.to_thread(
            agent.checkpoint_store.load, "event-handler-failure"
        )
        assert checkpoint is not None and checkpoint.status == RunStatus.COMPLETED

    asyncio.run(scenario())


def test_async_dispatcher_records_metrics_without_event_callback(tmp_path: Path) -> None:
    from agent_engineering.metrics import InMemoryMetricsRecorder

    async def scenario() -> None:
        recorder = InMemoryMetricsRecorder()
        dispatcher, _, _, _ = build_dispatcher(
            tmp_path / "dispatch-metrics.db",
            metrics_recorder=recorder,
        )
        await dispatcher.submit("Metric task", run_id="metrics-run")
        outcome = await dispatcher.run_once()

        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.COMPLETED
        points = recorder.snapshot()
        assert any(
            point.name == "dispatcher.events"
            and dict(point.labels).get("event_type") == "dispatch.claim_acquired"
            for point in points
        )
        assert any(
            point.name == "queue.wait_duration_seconds"
            and point.kind.value == "observation"
            for point in points
        )
        assert any(
            point.name == "dispatcher.duration_ms"
            and dict(point.labels).get("status") == "completed"
            for point in points
        )
        assert all("metrics-run" not in repr(point) for point in points)

    asyncio.run(scenario())



def test_async_dispatcher_metrics_recorder_failure_does_not_change_execution(
    tmp_path: Path,
) -> None:
    class BrokenMetricsRecorder:
        def record(self, point) -> None:
            raise RuntimeError("metrics exporter unavailable")

    async def scenario() -> None:
        dispatcher, agent, _, provider = build_dispatcher(
            tmp_path / "broken-metrics.db",
            metrics_recorder=BrokenMetricsRecorder(),
        )
        await dispatcher.submit("Still execute", run_id="metrics-recorder-failure")
        outcome = await dispatcher.run_once()

        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.COMPLETED
        assert outcome.agent_result is not None
        assert outcome.agent_result.output == "async queued answer"
        assert provider.calls == 1
        checkpoint = await asyncio.to_thread(
            agent.checkpoint_store.load, "metrics-recorder-failure"
        )
        assert checkpoint is not None and checkpoint.status == RunStatus.COMPLETED

    asyncio.run(scenario())


def test_async_dispatcher_telemetry_failures_do_not_bypass_queue_fencing(
    tmp_path: Path,
) -> None:
    import threading

    def broken_handler(_event) -> None:
        raise RuntimeError("event exporter unavailable")

    class BrokenMetricsRecorder:
        def record(self, point) -> None:
            raise RuntimeError("metrics exporter unavailable")

    async def scenario() -> None:
        database = tmp_path / "telemetry-fencing.db"
        provider_entered = asyncio.Event()
        release_provider = asyncio.Event()
        renew_attempted = threading.Event()

        class BlockingProvider:
            async def complete(self, messages, tools=()):
                provider_entered.set()
                await release_provider.wait()
                return Message(role="assistant", content="stale result")

        class LosingRenewQueue(SQLiteRunQueue):
            def renew(self, task, lease_seconds, *, now=None):
                renew_attempted.set()
                return None

        dispatcher, agent, _, _ = build_dispatcher(
            database,
            BlockingProvider(),
            event_handler=broken_handler,
            metrics_recorder=BrokenMetricsRecorder(),
        )
        queue = LosingRenewQueue(database)
        dispatcher.queue = queue
        dispatcher.queue_lease_seconds = 0.3
        await dispatcher.submit("Do not commit after lease loss", run_id="telemetry-fencing")

        dispatch_task = asyncio.create_task(dispatcher.run_once())
        await provider_entered.wait()
        assert await asyncio.to_thread(renew_attempted.wait, 1)
        release_provider.set()

        outcome = await dispatch_task
        state = await asyncio.to_thread(
            agent.checkpoint_store.load, "telemetry-fencing"
        )
        task = await asyncio.to_thread(queue.load, "telemetry-fencing")

        assert outcome is not None
        assert "lost queue claim" in (outcome.error or "")
        assert task is not None and task.status == QueueTaskStatus.CLAIMED
        assert state is not None and state.status == RunStatus.RUNNING
        assert [message.role for message in state.messages] == ["system", "user"]

    asyncio.run(scenario())



def test_async_dispatcher_retries_after_run_lease_loss(tmp_path: Path) -> None:
    async def scenario() -> None:
        events = []
        dispatcher, _, _, provider = build_dispatcher(
            tmp_path / "run-lease-lost.db",
            event_handler=events.append,
        )

        async def lose_run_lease(run_id: str, *, run_guard=None):
            from agent_engineering.worker import WorkerLeaseLost

            raise WorkerLeaseLost(f"worker lease lost for run: {run_id}")

        dispatcher.worker.resume = lose_run_lease
        await dispatcher.submit("Retry after lease loss", run_id="run-lease-lost")

        outcome = await dispatcher.run_once()

        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.PENDING
        assert "WorkerLeaseLost" in (outcome.error or "")
        assert [event.event_type for event in events][-2:] == [
            DispatchEventType.RUN_LEASE_LOST,
            DispatchEventType.RETRY_SCHEDULED,
        ]
        assert provider.calls == 0

    asyncio.run(scenario())
