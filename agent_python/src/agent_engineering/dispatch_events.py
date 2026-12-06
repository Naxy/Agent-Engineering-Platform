"""Metadata-only lifecycle events emitted by the durable async dispatcher."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum


class DispatchEventType(StrEnum):
    """Stable event names for durable queue/dispatcher lifecycle transitions."""

    CLAIM_ACQUIRED = "dispatch.claim_acquired"
    DISPATCH_STARTED = "dispatch.started"
    DISPATCH_COMPLETED = "dispatch.completed"
    INTERVENTION_PAUSED = "dispatch.intervention_paused"
    INTERVENTION_CANCELLED = "dispatch.intervention_cancelled"
    RETRY_SCHEDULED = "dispatch.retry_scheduled"
    DEAD_LETTERED = "dispatch.dead_lettered"
    QUEUE_LEASE_LOST = "dispatch.queue_lease_lost"
    RUN_LEASE_CONTENTION = "dispatch.run_lease_contention"
    RUN_LEASE_LOST = "dispatch.run_lease_lost"
    DRAINING = "dispatcher.draining"
    STOPPED = "dispatcher.stopped"


@dataclass(frozen=True, slots=True)
class DispatchEvent:
    """Immutable, metadata-only event; never carries task payloads or raw errors."""

    event_type: DispatchEventType
    timestamp: str
    dispatcher_id: str
    run_id: str | None = None
    worker_id: str | None = None
    attempt: int | None = None
    queue_lease_token: int | None = None
    status: str | None = None
    error_type: str | None = None
    duration_ms: float | None = None

    @classmethod
    def create(
        cls,
        event_type: DispatchEventType,
        *,
        dispatcher_id: str,
        run_id: str | None = None,
        worker_id: str | None = None,
        attempt: int | None = None,
        queue_lease_token: int | None = None,
        status: str | None = None,
        error_type: str | None = None,
        duration_ms: float | None = None,
    ) -> DispatchEvent:
        """Create an event with a timezone-aware timestamp."""
        return cls(
            event_type=event_type,
            timestamp=datetime.now(UTC).isoformat(),
            dispatcher_id=dispatcher_id,
            run_id=run_id,
            worker_id=worker_id,
            attempt=attempt,
            queue_lease_token=queue_lease_token,
            status=status,
            error_type=error_type,
            duration_ms=duration_ms,
        )
