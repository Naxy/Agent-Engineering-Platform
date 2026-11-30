import asyncio

import pytest

from agent_engineering.admission import (
    AdmissionClosed,
    AdmissionRejected,
    AdmissionTimeout,
    AsyncAdmissionController,
)


def test_admission_never_exceeds_configured_concurrency() -> None:
    async def scenario() -> None:
        controller = AsyncAdmissionController(max_concurrent=2)
        active = 0
        peak = 0

        async def work() -> None:
            nonlocal active, peak
            async with await controller.acquire():
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.01)
                active -= 1

        await asyncio.gather(*(work() for _ in range(8)))
        assert peak == 2
        assert controller.active == 0
        assert controller.waiting == 0

    asyncio.run(scenario())


def test_saturated_admission_can_reject_immediately() -> None:
    async def scenario() -> None:
        controller = AsyncAdmissionController(max_concurrent=1)
        permit = await controller.acquire()
        with pytest.raises(AdmissionRejected):
            await controller.acquire(wait=False)
        await permit.release()

    asyncio.run(scenario())


def test_waiter_limit_rejects_excess_waiters() -> None:
    async def scenario() -> None:
        controller = AsyncAdmissionController(max_concurrent=1, max_waiters=1)
        permit = await controller.acquire()
        waiter = asyncio.create_task(controller.acquire())
        await asyncio.sleep(0)
        assert controller.waiting == 1
        with pytest.raises(AdmissionRejected, match="wait queue is full"):
            await controller.acquire()
        await permit.release()
        next_permit = await waiter
        await next_permit.release()

    asyncio.run(scenario())


def test_admission_wait_timeout_does_not_leak_waiter_count() -> None:
    async def scenario() -> None:
        controller = AsyncAdmissionController(max_concurrent=1)
        permit = await controller.acquire()
        with pytest.raises(AdmissionTimeout):
            await controller.acquire(timeout=0.001)
        assert controller.waiting == 0
        await permit.release()

    asyncio.run(scenario())


def test_cancelling_waiter_removes_it_from_waiting_count() -> None:
    async def scenario() -> None:
        controller = AsyncAdmissionController(max_concurrent=1)
        permit = await controller.acquire()
        waiter = asyncio.create_task(controller.acquire())
        await asyncio.sleep(0)
        assert controller.waiting == 1
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert controller.waiting == 0
        await permit.release()

    asyncio.run(scenario())


def test_cancelling_holder_releases_capacity_with_context_manager() -> None:
    async def scenario() -> None:
        controller = AsyncAdmissionController(max_concurrent=1)
        started = asyncio.Event()

        async def holder() -> None:
            async with await controller.acquire():
                started.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(holder())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert controller.active == 0
        permit = await controller.acquire(wait=False)
        await permit.release()

    asyncio.run(scenario())


def test_permit_release_is_idempotent() -> None:
    async def scenario() -> None:
        controller = AsyncAdmissionController(max_concurrent=1)
        permit = await controller.acquire()
        await asyncio.gather(permit.release(), permit.release())
        await permit.release()
        assert permit.released
        assert controller.active == 0

    asyncio.run(scenario())


def test_close_rejects_new_and_wakes_waiting_callers() -> None:
    async def scenario() -> None:
        controller = AsyncAdmissionController(max_concurrent=1)
        permit = await controller.acquire()
        waiter = asyncio.create_task(controller.acquire())
        await asyncio.sleep(0)
        assert controller.waiting == 1
        await controller.close()
        with pytest.raises(AdmissionClosed):
            await waiter
        with pytest.raises(AdmissionClosed):
            await controller.acquire()
        assert controller.active == 1
        await permit.release()
        assert controller.active == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("value", [0, -1, True, 1.5])
def test_invalid_max_concurrent_is_rejected(value: object) -> None:
    with pytest.raises(ValueError):
        AsyncAdmissionController(value)  # type: ignore[arg-type]


@pytest.mark.parametrize("timeout", [-1, float("inf"), float("nan"), True])
def test_invalid_admission_timeout_is_rejected(timeout: float) -> None:
    controller = AsyncAdmissionController(max_concurrent=1)

    async def scenario() -> None:
        with pytest.raises(ValueError):
            await controller.acquire(timeout=timeout)

    asyncio.run(scenario())
