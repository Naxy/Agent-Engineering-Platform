"""Fault-injection acceptance for durable dispatch observability."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from agent_engineering.async_agent import AsyncAgent
from agent_engineering.async_dispatcher import AsyncRunDispatcher
from agent_engineering.async_tools import AsyncToolRegistry
from agent_engineering.checkpoint import RunStatus, SQLiteFencedCheckpointStore
from agent_engineering.execution import ToolOutcomeUnknown
from agent_engineering.metrics import MetricPoint
from agent_engineering.models import Message
from agent_engineering.queue import QueueTaskStatus, SQLiteRunQueue
from agent_engineering.worker import AsyncAgentWorker, SQLiteWorkerLeaseStore


class _FinalProvider:
    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, messages, tools=()):
        self.calls += 1
        return Message(role="assistant", content="completed despite telemetry failure")


class _BrokenMetricsRecorder:
    def record(self, point: MetricPoint) -> None:
        raise RuntimeError("private telemetry backend detail")


def _build_dispatcher(
    database: Path,
    *,
    event_handler: Any,
    metrics_recorder: Any,
    provider: Any | None = None,
) -> tuple[AsyncRunDispatcher, AsyncAgent, Any]:
    selected_provider = provider or _FinalProvider()
    agent = AsyncAgent(
        provider=selected_provider,
        tools=AsyncToolRegistry(),
        checkpoint_store=SQLiteFencedCheckpointStore(database),
    )
    worker = AsyncAgentWorker(
        agent,
        SQLiteWorkerLeaseStore(database),
        owner_id="fault-injection-worker",
        lease_seconds=2,
        heartbeat_interval=0.2,
    )
    dispatcher = AsyncRunDispatcher(
        queue=SQLiteRunQueue(database),
        agent=agent,
        worker=worker,
        owner_id="fault-injection-dispatcher",
        queue_lease_seconds=0.3,
        retry_delay_seconds=0,
        event_handler=event_handler,
        metrics_recorder=metrics_recorder,
    )
    return dispatcher, agent, selected_provider


def _broken_event_handler(_event) -> None:
    raise RuntimeError("private event exporter detail")


def test_event_and_metrics_failures_do_not_change_retry_or_completion(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        dispatcher, agent, provider = _build_dispatcher(
            tmp_path / "telemetry-retry.db",
            event_handler=_broken_event_handler,
            metrics_recorder=_BrokenMetricsRecorder(),
        )
        await dispatcher.submit("private retry payload", run_id="telemetry-retry")
        held = await asyncio.to_thread(
            dispatcher.worker.lease_store.acquire,
            "telemetry-retry",
            "competing-worker",
            30,
        )
        assert held is not None

        first = await dispatcher.run_once()
        assert first is not None
        assert first.task.status == QueueTaskStatus.PENDING
        assert first.task.attempts == 1
        assert "WorkerLeaseUnavailable" in (first.error or "")
        assert provider.calls == 0

        assert await asyncio.to_thread(dispatcher.worker.lease_store.release, held)
        second = await dispatcher.run_once()
        assert second is not None
        assert second.task.status == QueueTaskStatus.COMPLETED
        assert second.agent_result is not None
        assert second.agent_result.output == "completed despite telemetry failure"
        assert provider.calls == 1

        checkpoint = await asyncio.to_thread(
            agent.checkpoint_store.load, "telemetry-retry"
        )
        assert checkpoint is not None
        assert checkpoint.status == RunStatus.COMPLETED

    asyncio.run(scenario())


def test_event_and_metrics_failures_do_not_retry_unknown_tool_outcome(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        dispatcher, _, provider = _build_dispatcher(
            tmp_path / "telemetry-unknown.db",
            event_handler=_broken_event_handler,
            metrics_recorder=_BrokenMetricsRecorder(),
        )

        async def unknown_outcome(_run_id: str, *, run_guard=None):
            raise ToolOutcomeUnknown("external side effect outcome needs reconciliation")

        dispatcher.worker.resume = unknown_outcome
        await dispatcher.submit(
            "private unknown-outcome payload", run_id="telemetry-unknown"
        )

        outcome = await dispatcher.run_once()
        assert outcome is not None
        assert outcome.task.status == QueueTaskStatus.DEAD
        assert outcome.task.attempts == 1
        assert "ToolOutcomeUnknown" in (outcome.error or "")
        assert provider.calls == 0

    asyncio.run(scenario())


def test_telemetry_failures_do_not_weaken_queue_lease_fencing(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        provider_entered = asyncio.Event()
        release_provider = asyncio.Event()
        renewal_attempted = threading.Event()

        class BlockingProvider:
            async def complete(self, messages, tools=()):
                provider_entered.set()
                await release_provider.wait()
                return Message(role="assistant", content="stale result")

        class LosingRenewQueue(SQLiteRunQueue):
            def renew(self, task, lease_seconds, *, now=None):
                renewal_attempted.set()
                return None

        database = tmp_path / "telemetry-lease-loss.db"
        dispatcher, agent, _ = _build_dispatcher(
            database,
            event_handler=_broken_event_handler,
            metrics_recorder=_BrokenMetricsRecorder(),
            provider=BlockingProvider(),
        )
        queue = LosingRenewQueue(database)
        dispatcher.queue = queue
        await dispatcher.submit("private lease-loss payload", run_id="telemetry-lease-loss")

        dispatch_task = asyncio.create_task(dispatcher.run_once())
        await provider_entered.wait()
        assert await asyncio.to_thread(renewal_attempted.wait, 1)
        release_provider.set()

        outcome = await dispatch_task
        task = await asyncio.to_thread(queue.load, "telemetry-lease-loss")
        checkpoint = await asyncio.to_thread(
            agent.checkpoint_store.load, "telemetry-lease-loss"
        )

        assert outcome is not None
        assert "lost queue claim" in (outcome.error or "")
        assert task is not None
        assert task.status == QueueTaskStatus.CLAIMED
        assert checkpoint is not None
        assert checkpoint.status == RunStatus.RUNNING
        assert [message.role for message in checkpoint.messages] == ["system", "user"]

    asyncio.run(scenario())


def test_opentelemetry_event_export_failure_is_best_effort(monkeypatch) -> None:
    import pytest

    pytest.importorskip("opentelemetry.sdk")
    from agent_engineering.dispatch_events import DispatchEvent, DispatchEventType
    from agent_engineering.integrations import opentelemetry as otel

    class BrokenSpan:
        def is_recording(self) -> bool:
            return True

        def add_event(self, *args, **kwargs) -> None:
            raise RuntimeError("private span exporter detail")

    monkeypatch.setattr(otel.trace, "get_current_span", lambda: BrokenSpan())
    recorder = otel.OpenTelemetryDispatchTraceRecorder()
    recorder(
        DispatchEvent.create(
            DispatchEventType.DISPATCH_COMPLETED,
            dispatcher_id="fault-injection-dispatcher",
            run_id="private-run-id",
            status="completed",
        )
    )
