"""Process-local lifecycle and graceful draining for the async runtime."""

from __future__ import annotations

import asyncio
import math
from enum import StrEnum

from agent_engineering.admission import AsyncAdmissionController


class RuntimeState(StrEnum):
    """Observable state of an async runtime lifecycle."""

    RUNNING = "RUNNING"
    DRAINING = "DRAINING"
    STOPPED = "STOPPED"


class RuntimeDrainTimeout(TimeoutError):
    """Raised when a caller's graceful-drain wait budget expires."""


class AsyncRuntimeLifecycle:
    """Coordinate admission closure and a shared, cancellation-safe drain.

    The lifecycle owns the admission controller's closure. It does not cancel
    active tasks; they finish by releasing their admission permits.
    """

    def __init__(self, admission_controller: AsyncAdmissionController) -> None:
        if not isinstance(admission_controller, AsyncAdmissionController):
            raise TypeError("admission_controller must be an AsyncAdmissionController")
        self._admission = admission_controller
        self._state = RuntimeState.RUNNING
        self._condition = asyncio.Condition()
        self._drain_task: asyncio.Task[None] | None = None

    @property
    def state(self) -> RuntimeState:
        """Return the current lifecycle state."""
        return self._state

    @property
    def active(self) -> int:
        """Return the number of active admission permits."""
        return self._admission.active

    @property
    def waiting(self) -> int:
        """Return the number of callers waiting for admission."""
        return self._admission.waiting

    async def shutdown(self, timeout: float | None = None) -> None:
        """Close admission and await the shared drain.

        A timeout or cancellation only stops this caller's wait. The shared
        drain task continues and transitions the lifecycle to STOPPED once all
        acquired permits have been released.
        """
        self._validate_timeout(timeout)
        async with self._condition:
            if self._state is RuntimeState.RUNNING:
                self._state = RuntimeState.DRAINING
                await self._admission.close()
                self._drain_task = asyncio.create_task(self._drain())
                self._condition.notify_all()
            drain_task = self._drain_task

        if drain_task is None:
            return
        await self._await_drain(drain_task, timeout)

    async def wait_closed(self, timeout: float | None = None) -> None:
        """Wait until shutdown has begun and the lifecycle reaches STOPPED."""
        self._validate_timeout(timeout)
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout

        async with self._condition:
            while self._state is RuntimeState.RUNNING:
                remaining = self._remaining(deadline, loop.time())
                try:
                    if remaining is None:
                        await self._condition.wait()
                    else:
                        await asyncio.wait_for(self._condition.wait(), remaining)
                except TimeoutError as exc:
                    raise RuntimeDrainTimeout(
                        "timed out waiting for runtime shutdown to begin"
                    ) from exc
            drain_task = self._drain_task

        if drain_task is not None:
            await self._await_drain(drain_task, self._remaining(deadline, loop.time()))

    async def _drain(self) -> None:
        await self._admission.wait_for_idle()
        async with self._condition:
            self._state = RuntimeState.STOPPED
            self._condition.notify_all()

    async def _await_drain(
        self, drain_task: asyncio.Task[None], timeout: float | None
    ) -> None:
        if drain_task.done():
            await drain_task
            return
        try:
            await asyncio.wait_for(asyncio.shield(drain_task), timeout)
        except TimeoutError as exc:
            raise RuntimeDrainTimeout(
                "runtime drain did not complete before the timeout"
            ) from exc

    @staticmethod
    def _validate_timeout(timeout: float | None) -> None:
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            raise ValueError("timeout must be a finite non-negative number or None")

    @staticmethod
    def _remaining(deadline: float | None, now: float) -> float | None:
        return None if deadline is None else max(0.0, deadline - now)
