"""Queue aggregate metrics built on the existing provider-neutral recorder."""

from __future__ import annotations

from agent_engineering.metrics import MetricKind, MetricsRecorder, record_metric
from agent_engineering.queue import QueueSummary, RunQueue


def record_queue_summary(
    queue: RunQueue,
    recorder: MetricsRecorder | None,
    *,
    now: float | None = None,
) -> QueueSummary:
    """Record a metadata-only queue snapshot and return it to the caller.

    Counts are observations (snapshot values), not monotonic counters. No task,
    worker, owner, run, or lease identifiers are emitted as metric labels.
    """
    summary = queue.summarize(now=now)
    for status in ("pending", "claimed", "completed", "dead"):
        record_metric(
            recorder,
            "queue.tasks",
            getattr(summary, status),
            kind=MetricKind.OBSERVATION,
            labels={"status": status},
        )
    for name, value in (
        ("queue.oldest_pending_age_seconds", summary.oldest_pending_age_seconds),
        ("queue.oldest_claimed_age_seconds", summary.oldest_claimed_age_seconds),
    ):
        if value is not None:
            record_metric(
                recorder,
                name,
                value,
                kind=MetricKind.OBSERVATION,
            )
    return summary
