import asyncio

import pytest

from agent_engineering.admission import AdmissionClosed, AsyncAdmissionController
from agent_engineering.runtime_lifecycle import (
    AsyncRuntimeLifecycle,
    RuntimeDrainTimeout,
    RuntimeState,
)


def test_shutdown_stops_immediately_when_no_permits_are_active() -> None:
    async def scenario() -> None:
        admission = AsyncAdmissionController(max_concurrent=2)
        lifecycle = AsyncRuntimeLifecycle(admission)

        await lifecycle.shutdown()

        assert lifecycle.state is RuntimeState.STOPPED
        assert admission.closed
        assert lifecycle.active == 0

    asyncio.run(scenario())


def test_shutdown_drains_active_permits_and_closes_admission() -> None:
    async def scenario() -> None:
        admission = AsyncAdmissionController(max_concurrent=1)
        lifecycle = AsyncRuntimeLifecycle(admission)
        permit = await admission.acquire()

        shutdown = asyncio.create_task(lifecycle.shutdown())
        await asyncio.sleep(0)

        assert lifecycle.state is RuntimeState.DRAINING
        assert admission.closed
        with pytest.raises(AdmissionClosed):
            await admission.acquire()

        await permit.release()
        await shutdown
        assert lifecycle.state is RuntimeState.STOPPED

    asyncio.run(scenario())


def test_shutdown_timeout_leaves_drain_running_and_can_be_retried() -> None:
    async def scenario() -> None:
        admission = AsyncAdmissionController(max_concurrent=1)
        lifecycle = AsyncRuntimeLifecycle(admission)
        permit = await admission.acquire()

        with pytest.raises(RuntimeDrainTimeout):
            await lifecycle.shutdown(timeout=0.001)

        assert lifecycle.state is RuntimeState.DRAINING
        await permit.release()
        await lifecycle.wait_closed(timeout=1)
        assert lifecycle.state is RuntimeState.STOPPED

    asyncio.run(scenario())


def test_concurrent_shutdown_callers_share_drain_and_are_idempotent() -> None:
    async def scenario() -> None:
        admission = AsyncAdmissionController(max_concurrent=1)
        lifecycle = AsyncRuntimeLifecycle(admission)
        permit = await admission.acquire()

        first = asyncio.create_task(lifecycle.shutdown(timeout=1))
        second = asyncio.create_task(lifecycle.shutdown(timeout=1))
        await asyncio.sleep(0)
        await permit.release()
        await asyncio.gather(first, second, lifecycle.shutdown())

        assert lifecycle.state is RuntimeState.STOPPED

    asyncio.run(scenario())


def test_timed_out_caller_does_not_cancel_shared_drain_for_other_callers() -> None:
    async def scenario() -> None:
        admission = AsyncAdmissionController(max_concurrent=1)
        lifecycle = AsyncRuntimeLifecycle(admission)
        permit = await admission.acquire()

        with pytest.raises(RuntimeDrainTimeout):
            await lifecycle.shutdown(timeout=0.001)

        second = asyncio.create_task(lifecycle.shutdown(timeout=1))
        await asyncio.sleep(0)
        await permit.release()
        await second
        assert lifecycle.state is RuntimeState.STOPPED

    asyncio.run(scenario())


def test_cancelling_shutdown_caller_does_not_cancel_shared_drain() -> None:
    async def scenario() -> None:
        admission = AsyncAdmissionController(max_concurrent=1)
        lifecycle = AsyncRuntimeLifecycle(admission)
        permit = await admission.acquire()

        caller = asyncio.create_task(lifecycle.shutdown())
        await asyncio.sleep(0)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller

        await permit.release()
        await lifecycle.wait_closed(timeout=1)
        assert lifecycle.state is RuntimeState.STOPPED

    asyncio.run(scenario())


def test_wait_closed_can_start_before_shutdown_and_waits_for_terminal_state() -> None:
    async def scenario() -> None:
        admission = AsyncAdmissionController(max_concurrent=1)
        lifecycle = AsyncRuntimeLifecycle(admission)
        permit = await admission.acquire()

        waiter = asyncio.create_task(lifecycle.wait_closed(timeout=1))
        await asyncio.sleep(0)
        shutdown = asyncio.create_task(lifecycle.shutdown())
        await asyncio.sleep(0)

        assert lifecycle.state is RuntimeState.DRAINING
        await permit.release()
        await asyncio.gather(waiter, shutdown)
        assert lifecycle.state is RuntimeState.STOPPED

    asyncio.run(scenario())


def test_wait_closed_timeout_does_not_change_lifecycle_state() -> None:
    async def scenario() -> None:
        lifecycle = AsyncRuntimeLifecycle(AsyncAdmissionController(max_concurrent=1))

        with pytest.raises(RuntimeDrainTimeout):
            await lifecycle.wait_closed(timeout=0.001)

        assert lifecycle.state is RuntimeState.RUNNING

    asyncio.run(scenario())


@pytest.mark.parametrize("timeout", [-1, float("inf"), float("nan"), True])
def test_invalid_lifecycle_timeout_is_rejected(timeout: float) -> None:
    lifecycle = AsyncRuntimeLifecycle(AsyncAdmissionController(max_concurrent=1))

    async def scenario() -> None:
        with pytest.raises(ValueError):
            await lifecycle.shutdown(timeout=timeout)
        with pytest.raises(ValueError):
            await lifecycle.wait_closed(timeout=timeout)

    asyncio.run(scenario())


def test_async_agent_permit_is_drained_by_runtime_lifecycle() -> None:
    from agent_engineering.async_agent import AsyncAgent
    from agent_engineering.async_tools import AsyncToolRegistry
    from agent_engineering.models import Message

    async def scenario() -> None:
        provider_started = asyncio.Event()
        release_provider = asyncio.Event()

        class BlockingProvider:
            async def complete(self, messages, tools=()):
                provider_started.set()
                await release_provider.wait()
                return Message(role="assistant", content="finished")

        admission = AsyncAdmissionController(max_concurrent=1)
        lifecycle = AsyncRuntimeLifecycle(admission)
        agent = AsyncAgent(
            provider=BlockingProvider(),
            tools=AsyncToolRegistry(),
            admission_controller=admission,
        )

        run_task = asyncio.create_task(agent.run("hello"))
        await provider_started.wait()
        assert admission.active == 1

        with pytest.raises(RuntimeDrainTimeout):
            await lifecycle.shutdown(timeout=0)

        assert lifecycle.state is RuntimeState.DRAINING
        assert admission.closed
        release_provider.set()

        assert await run_task == "finished"
        await lifecycle.wait_closed(timeout=1)
        assert lifecycle.state is RuntimeState.STOPPED
        assert admission.active == 0

    asyncio.run(scenario())
