"""Process-local admission control for native async runtime work."""

from __future__ import annotations

import asyncio
import math


class AdmissionError(RuntimeError):
    """Base class for admission-control failures."""


class AdmissionRejected(AdmissionError):
    """Raised when capacity is full and the caller cannot wait."""


class AdmissionClosed(AdmissionError):
    """Raised when admission has been closed."""


class AdmissionTimeout(AdmissionError):
    """Raised when the admission wait budget expires."""


class AsyncAdmissionController:
    """Bound concurrent work in one asyncio event loop/process.

    Waiter ordering is not guaranteed to be FIFO. This is not distributed
    coordination and does not replace durable queue or worker-lease ownership.
    """

    def __init__(self, max_concurrent: int, *, max_waiters: int | None = None) -> None:
        if (
            isinstance(max_concurrent, bool)
            or not isinstance(max_concurrent, int)
            or max_concurrent < 1
        ):
            raise ValueError("max_concurrent must be an integer greater than zero")
        if max_waiters is not None and (
            isinstance(max_waiters, bool)
            or not isinstance(max_waiters, int)
            or max_waiters < 0
        ):
            raise ValueError("max_waiters must be a non-negative integer or None")
        self.max_concurrent = max_concurrent
        self.max_waiters = max_waiters
        self._condition = asyncio.Condition()
        self._active = 0
        self._waiting = 0
        self._closed = False

    @property
    def active(self) -> int:
        return self._active

    @property
    def waiting(self) -> int:
        return self._waiting

    @property
    def closed(self) -> bool:
        return self._closed

    async def acquire(
        self, *, wait: bool = True, timeout: float | None = None
    ) -> AdmissionPermit:
        """Acquire a permit; timeout applies only to waiting for admission."""
        if not isinstance(wait, bool):
            raise ValueError("wait must be a boolean")
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            raise ValueError("timeout must be a finite non-negative number or None")

        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        counted_waiter = False
        try:
            while True:
                async with self._condition:
                    if self._closed:
                        raise AdmissionClosed("runtime admission is closed")
                    if self._active < self.max_concurrent:
                        self._active += 1
                        return AdmissionPermit(self)
                    if not wait:
                        raise AdmissionRejected("runtime capacity is exhausted")
                    if not counted_waiter:
                        if self.max_waiters is not None and self._waiting >= self.max_waiters:
                            raise AdmissionRejected("runtime admission wait queue is full")
                        self._waiting += 1
                        counted_waiter = True
                    remaining = None if deadline is None else deadline - loop.time()
                    if remaining is not None and remaining <= 0:
                        raise AdmissionTimeout("timed out waiting for runtime capacity")
                    try:
                        if remaining is None:
                            await self._condition.wait()
                        else:
                            await asyncio.wait_for(self._condition.wait(), remaining)
                    except TimeoutError as exc:
                        raise AdmissionTimeout(
                            "timed out waiting for runtime capacity"
                        ) from exc
        finally:
            if counted_waiter:
                async with self._condition:
                    self._waiting -= 1
                    self._condition.notify_all()

    async def close(self) -> None:
        """Reject new work and wake waiters; acquired permits remain valid."""
        async with self._condition:
            self._closed = True
            self._condition.notify_all()

    async def wait_for_idle(self) -> None:
        """Wait until all acquired permits have been released."""
        async with self._condition:
            while self._active:
                await self._condition.wait()

    async def _release(self) -> None:
        async with self._condition:
            if self._active < 1:
                raise RuntimeError("admission permit accounting underflow")
            self._active -= 1
            self._condition.notify_all()


class AdmissionPermit:
    """An idempotently releasable capacity lease."""

    def __init__(self, controller: AsyncAdmissionController) -> None:
        self._controller = controller
        self._released = False
        self._release_lock = asyncio.Lock()

    @property
    def released(self) -> bool:
        return self._released

    async def release(self) -> None:
        """Release once; shield permit accounting from caller cancellation."""
        async with self._release_lock:
            if self._released:
                return
            self._released = True
            await asyncio.shield(self._controller._release())

    async def __aenter__(self) -> AdmissionPermit:
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.release()
