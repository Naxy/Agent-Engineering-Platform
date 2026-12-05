"""Cooperative cancellation and monotonic run-deadline primitives.

These controls are process-local. They do not forcibly interrupt a synchronous
provider request or tool function that is already executing.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass


class RunCancelledError(RuntimeError):
    """Raised when a run observes a cooperative cancellation request."""


class RunDeadlineExceeded(TimeoutError):
    """Raised when a run observes that its total execution budget has expired."""


class CancellationToken:
    """Thread-safe, one-way cancellation signal shared by a run's components."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._reason: str | None = None

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> str | None:
        with self._lock:
            return self._reason

    def cancel(self, reason: str | None = None) -> bool:
        """Request cancellation; return True only for the first request."""
        with self._lock:
            if self._event.is_set():
                return False
            self._reason = reason
            self._event.set()
            return True

    def raise_if_cancelled(self) -> None:
        """Raise RunCancelledError if cancellation has been requested."""
        if self._event.is_set():
            detail = f": {self.reason}" if self.reason else ""
            raise RunCancelledError(f"run was cancelled{detail}")


@dataclass(frozen=True, slots=True)
class RunDeadline:
    """An absolute deadline measured by a monotonic clock."""

    deadline_at: float
    _clock: Callable[[], float] = time.monotonic

    def __post_init__(self) -> None:
        if not math.isfinite(self.deadline_at):
            raise ValueError("deadline_at must be finite")

    @classmethod
    def after(
        cls,
        timeout_seconds: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> RunDeadline:
        """Create a deadline relative to the supplied monotonic clock."""
        if isinstance(timeout_seconds, bool) or not math.isfinite(timeout_seconds):
            raise ValueError("timeout_seconds must be a finite number")
        if timeout_seconds < 0:
            raise ValueError("timeout_seconds must not be negative")
        return cls(deadline_at=clock() + timeout_seconds, _clock=clock)

    @property
    def remaining_seconds(self) -> float:
        """Return remaining budget, clamped to zero."""
        return max(0.0, self.deadline_at - self._clock())

    @property
    def is_expired(self) -> bool:
        return self._clock() >= self.deadline_at

    def raise_if_expired(self) -> None:
        """Raise RunDeadlineExceeded after the deadline has elapsed."""
        if self.is_expired:
            raise RunDeadlineExceeded("run deadline exceeded")


@dataclass(frozen=True, slots=True)
class RunControl:
    """Combined cancellation and deadline checks for safe execution points."""

    cancellation: CancellationToken | None = None
    deadline: RunDeadline | None = None
    before_step: Callable[[], None] | None = None

    def check(self) -> None:
        """Check controls before starting the next unit of work."""
        if self.cancellation is not None:
            self.cancellation.raise_if_cancelled()
        if self.deadline is not None:
            self.deadline.raise_if_expired()
        if self.before_step is not None:
            self.before_step()
