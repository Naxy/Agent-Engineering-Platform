"""Vendor-neutral metric primitives with bounded, low-cardinality dimensions."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol


class MetricKind(StrEnum):
    COUNTER = "counter"
    OBSERVATION = "observation"


_ALLOWED_LABELS = frozenset({"event_type", "tool_name", "status", "error_type", "task_status"})
_MAX_LABEL_VALUE = 64


@dataclass(frozen=True, slots=True)
class MetricPoint:
    """One numeric metric sample; labels intentionally exclude run/task identifiers."""

    name: str
    kind: MetricKind
    value: float
    timestamp: str
    labels: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        normalized_name = self.name.replace(".", "_").replace("_", "")
        if not self.name or len(self.name) > 128 or not normalized_name.isalnum():
            raise ValueError("metric name must be a non-empty identifier up to 128 characters")
        if not math.isfinite(self.value):
            raise ValueError("metric value must be finite")
        if self.kind == MetricKind.COUNTER and self.value < 0:
            raise ValueError("counter increments must be non-negative")
        try:
            parsed = datetime.fromisoformat(self.timestamp)
        except ValueError as exc:
            raise ValueError("timestamp must be ISO-8601") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        normalized: list[tuple[str, str]] = []
        for key, value in self.labels:
            if key not in _ALLOWED_LABELS:
                raise ValueError(f"unsupported metric label: {key}")
            if not isinstance(value, str) or not value or len(value) > _MAX_LABEL_VALUE:
                raise ValueError("metric label values must be non-empty strings up to 64 chars")
            normalized.append((key, value))
        object.__setattr__(self, "labels", tuple(sorted(normalized)))

    @classmethod
    def create(
        cls,
        name: str,
        value: float,
        *,
        kind: MetricKind = MetricKind.COUNTER,
        labels: dict[str, str] | None = None,
    ) -> MetricPoint:
        return cls(
            name=name,
            kind=kind,
            value=float(value),
            timestamp=datetime.now(UTC).isoformat(),
            labels=tuple((labels or {}).items()),
        )


class MetricsRecorder(Protocol):
    """Storage/export adapter for metric samples."""

    def record(self, point: MetricPoint) -> None: ...


class InMemoryMetricsRecorder:
    """Thread-safe recorder intended for tests, local inspection, and small demos."""

    def __init__(self) -> None:
        self._points: list[MetricPoint] = []
        self._lock = threading.RLock()

    def record(self, point: MetricPoint) -> None:
        if not isinstance(point, MetricPoint):
            raise TypeError("point must be a MetricPoint")
        with self._lock:
            self._points.append(point)

    def snapshot(self) -> tuple[MetricPoint, ...]:
        with self._lock:
            return tuple(self._points)

    def clear(self) -> None:
        with self._lock:
            self._points.clear()


def record_metric(
    recorder: MetricsRecorder | None,
    name: str,
    value: float,
    *,
    kind: MetricKind = MetricKind.COUNTER,
    labels: dict[str, str] | None = None,
) -> bool:
    """Record best-effort telemetry without changing application execution semantics."""
    if recorder is None:
        return False
    point = MetricPoint.create(name, value, kind=kind, labels=labels)
    try:
        recorder.record(point)
    except Exception:
        return False
    return True
