"""Provider-independent trace and span primitives with lightweight persistence."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol
from uuid import uuid4

Scalar = str | int | float | bool | None
_SENSITIVE_KEY_PARTS = (
    "authorization", "api_key", "apikey", "secret", "password", "token",
    "prompt", "message", "content", "input", "output", "argument", "result",
    "email", "phone", "cookie", "credential", "private_key",
)
_SAFE_NUMERIC_METRIC_KEYS = frozenset({
    "prompt_units", "completion_units", "total_units", "cached_prompt_units",
    "reasoning_units",
})


class SpanKind(StrEnum):
    INTERNAL = "internal"
    AGENT = "agent"
    MODEL = "model"
    TOOL = "tool"
    TASK = "task"


class SpanStatus(StrEnum):
    UNSET = "unset"
    OK = "ok"
    ERROR = "error"


class TraceConflict(RuntimeError):
    """Raised when a span ID is already present in a trace store."""


def _timestamp(value: str, field_name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return parsed


def _safe_attributes(attributes: dict[str, Scalar]) -> tuple[tuple[str, Scalar], ...]:
    if not isinstance(attributes, dict):
        raise TypeError("attributes must be a dictionary")
    safe: list[tuple[str, Scalar]] = []
    for key, value in attributes.items():
        if not isinstance(key, str) or not key.strip() or len(key) > 128:
            raise ValueError("attribute keys must be non-empty strings up to 128 chars")
        if not isinstance(value, (str, int, float, bool, type(None))):
            raise TypeError("attribute values must be scalar")
        lowered = key.casefold().replace("-", "_")
        # A fencing token is a coordination epoch, not an authentication secret.
        normalized_key = lowered.replace(".", "_")
        safe_numeric_metric = normalized_key in _SAFE_NUMERIC_METRIC_KEYS
        if safe_numeric_metric and value is not None and (
            type(value) is not int or value < 0
        ):
            value = "[REDACTED]"
        elif (
            not safe_numeric_metric
            and normalized_key != "fencing_token"
            and any(part in normalized_key for part in _SENSITIVE_KEY_PARTS)
        ):
            value = "[REDACTED]"
        elif isinstance(value, str):
            value = value[:256]
        safe.append((key, value))
    return tuple(sorted(safe))


@dataclass(frozen=True, slots=True)
class TraceSpan:
    """A single span. Attributes are normalized and sensitive-key values redacted."""

    trace_id: str
    span_id: str
    name: str
    kind: SpanKind = SpanKind.INTERNAL
    parent_span_id: str | None = None
    status: SpanStatus = SpanStatus.UNSET
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    ended_at: str | None = None
    attributes: tuple[tuple[str, Scalar], ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.trace_id, str) or not self.trace_id
            or len(self.trace_id) > 128
            or not isinstance(self.span_id, str) or not self.span_id
            or len(self.span_id) > 128
            or not isinstance(self.name, str) or not self.name.strip()
            or len(self.name) > 128
        ):
            raise ValueError("trace_id, span_id and name must be non-empty strings up to 128 chars")
        if self.parent_span_id is not None and (
            not isinstance(self.parent_span_id, str) or not self.parent_span_id
            or len(self.parent_span_id) > 128
        ):
            raise ValueError("parent_span_id must be a non-empty string up to 128 chars")
        if self.parent_span_id == self.span_id:
            raise ValueError("a span cannot be its own parent")
        start = _timestamp(self.started_at, "started_at")
        if self.ended_at is not None:
            end = _timestamp(self.ended_at, "ended_at")
            if end < start:
                raise ValueError("ended_at cannot be earlier than started_at")
        normalized = _safe_attributes(dict(self.attributes))
        object.__setattr__(self, "attributes", normalized)

    @classmethod
    def create(
        cls,
        *,
        trace_id: str,
        name: str,
        kind: SpanKind = SpanKind.INTERNAL,
        parent_span_id: str | None = None,
        status: SpanStatus = SpanStatus.UNSET,
        started_at: str | None = None,
        ended_at: str | None = None,
        attributes: dict[str, Scalar] | None = None,
    ) -> TraceSpan:
        return cls(
            trace_id=trace_id,
            span_id=uuid4().hex,
            name=name,
            kind=kind,
            parent_span_id=parent_span_id,
            status=status,
            started_at=started_at or datetime.now(UTC).isoformat(),
            ended_at=ended_at,
            attributes=tuple((attributes or {}).items()),
        )

    @property
    def duration_ms(self) -> float | None:
        if self.ended_at is None:
            return None
        start = _timestamp(self.started_at, "started_at")
        end = _timestamp(self.ended_at, "ended_at")
        return (end - start).total_seconds() * 1000

    def to_dict(self) -> dict[str, object]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "name": self.name,
            "kind": self.kind.value,
            "status": self.status.value,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "attributes": dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> TraceSpan:
        attrs = value.get("attributes") or {}
        if not isinstance(attrs, dict):
            raise ValueError("attributes must be an object")
        return cls(
            trace_id=str(value["trace_id"]),
            span_id=str(value["span_id"]),
            parent_span_id=value.get("parent_span_id"),  # type: ignore[arg-type]
            name=str(value["name"]),
            kind=SpanKind(str(value.get("kind", SpanKind.INTERNAL.value))),
            status=SpanStatus(str(value.get("status", SpanStatus.UNSET.value))),
            started_at=str(value["started_at"]),
            ended_at=value.get("ended_at"),  # type: ignore[arg-type]
            attributes=tuple(attrs.items()),
        )


class TraceStore(Protocol):
    def append(self, span: TraceSpan) -> None: ...

    def get_trace(self, trace_id: str) -> tuple[TraceSpan, ...]: ...

    def delete_trace(self, trace_id: str) -> int: ...

    def delete_before(self, cutoff: str) -> int: ...


class InMemoryTraceStore:
    """Thread-safe in-memory trace store for tests and local development."""

    def __init__(self) -> None:
        self._spans: dict[str, dict[str, TraceSpan]] = {}
        self._lock = threading.RLock()

    def append(self, span: TraceSpan) -> None:
        with self._lock:
            trace = self._spans.setdefault(span.trace_id, {})
            if span.span_id in trace:
                raise TraceConflict(f"span already exists: {span.span_id}")
            trace[span.span_id] = span

    def get_trace(self, trace_id: str) -> tuple[TraceSpan, ...]:
        with self._lock:
            spans = tuple(self._spans.get(trace_id, {}).values())
        return tuple(sorted(spans, key=lambda item: (item.started_at, item.span_id)))

    def delete_trace(self, trace_id: str) -> int:
        if not isinstance(trace_id, str) or not trace_id:
            raise ValueError("trace_id must be a non-empty string")
        with self._lock:
            removed = self._spans.pop(trace_id, {})
            return len(removed)

    def delete_before(self, cutoff: str) -> int:
        boundary = _timestamp(cutoff, "cutoff")
        with self._lock:
            expired: list[tuple[str, str]] = []
            for trace_id, spans in self._spans.items():
                for span_id, span in spans.items():
                    if _timestamp(span.started_at, "started_at") < boundary:
                        expired.append((trace_id, span_id))
            for trace_id, span_id in expired:
                del self._spans[trace_id][span_id]
                if not self._spans[trace_id]:
                    del self._spans[trace_id]
            return len(expired)


class SQLiteTraceStore:
    """SQLite-backed trace store for single-host persistence."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """Provide a transaction-scoped connection and always close it."""
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS trace_spans (
                    span_id TEXT PRIMARY KEY,
                    trace_id TEXT NOT NULL,
                    parent_span_id TEXT,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    attributes_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_trace_spans_trace "
                "ON trace_spans(trace_id, started_at, span_id)"
            )

    def append(self, span: TraceSpan) -> None:
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO trace_spans (
                        span_id, trace_id, parent_span_id, name, kind, status,
                        started_at, ended_at, attributes_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        span.span_id, span.trace_id, span.parent_span_id, span.name,
                        span.kind.value, span.status.value, span.started_at,
                        span.ended_at,
                        json.dumps(dict(span.attributes), ensure_ascii=False, allow_nan=False),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise TraceConflict(f"span already exists: {span.span_id}") from exc

    def get_trace(self, trace_id: str) -> tuple[TraceSpan, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM trace_spans WHERE trace_id = ? "
                "ORDER BY started_at, span_id",
                (trace_id,),
            ).fetchall()
        return tuple(
            TraceSpan.from_dict(
                {
                    "trace_id": row["trace_id"],
                    "span_id": row["span_id"],
                    "parent_span_id": row["parent_span_id"],
                    "name": row["name"],
                    "kind": row["kind"],
                    "status": row["status"],
                    "started_at": row["started_at"],
                    "ended_at": row["ended_at"],
                    "attributes": json.loads(row["attributes_json"]),
                }
            )
            for row in rows
        )

    def delete_trace(self, trace_id: str) -> int:
        if not isinstance(trace_id, str) or not trace_id:
            raise ValueError("trace_id must be a non-empty string")
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM trace_spans WHERE trace_id = ?", (trace_id,)
            )
            return cursor.rowcount

    def delete_before(self, cutoff: str) -> int:
        boundary = _timestamp(cutoff, "cutoff").astimezone(UTC).isoformat()
        # julianday compares instants correctly even when stored ISO timestamps
        # use different UTC offsets; lexical text comparison would not.
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM trace_spans WHERE julianday(started_at) < julianday(?)",
                (boundary,),
            )
            return cursor.rowcount


@dataclass(slots=True)
class _ActiveAgentTrace:
    root_span_id: str
    started_at: str
    model_starts: dict[int, str] = field(default_factory=dict)
    tool_starts: dict[tuple[int | None, str], list[str]] = field(default_factory=dict)


class AgentTraceRecorder:
    """Translate Agent lifecycle events into hierarchical spans.

    The recorder stores metadata only; it never records message bodies, prompts,
    tool arguments, or tool results.
    """

    def __init__(self, store: TraceStore) -> None:
        self.store = store
        self._active: dict[str, _ActiveAgentTrace] = {}
        self._lock = threading.RLock()

    def __call__(self, event: object) -> None:
        from agent_engineering.runtime import AgentEvent, AgentEventType

        if not isinstance(event, AgentEvent):
            raise TypeError("event must be an AgentEvent")
        with self._lock:
            if event.event_type == AgentEventType.RUN_STARTED:
                self._active[event.run_id] = _ActiveAgentTrace(
                    root_span_id=uuid4().hex,
                    started_at=event.occurred_at,
                )
                return

            state = self._active.get(event.run_id)
            if state is None:
                return

            if event.event_type == AgentEventType.MODEL_REQUEST_STARTED:
                if event.turn is not None:
                    state.model_starts[event.turn] = event.occurred_at
                return

            if event.event_type == AgentEventType.MODEL_RESPONSE_RECEIVED:
                self._finish_model(
                    event.run_id, state, event.turn, event.occurred_at,
                    SpanStatus.OK, None,
                )
                return

            if event.event_type == AgentEventType.TOOL_EXECUTION_STARTED:
                key = (event.turn, event.tool_name or "unknown")
                state.tool_starts.setdefault(key, []).append(event.occurred_at)
                return

            if event.event_type in (
                AgentEventType.TOOL_EXECUTION_COMPLETED,
                AgentEventType.TOOL_EXECUTION_FAILED,
            ):
                key = (event.turn, event.tool_name or "unknown")
                starts = state.tool_starts.get(key, [])
                if starts:
                    started_at = starts.pop(0)
                    if not starts:
                        state.tool_starts.pop(key, None)
                    failed = event.event_type == AgentEventType.TOOL_EXECUTION_FAILED
                    self.store.append(
                        TraceSpan.create(
                            trace_id=event.run_id,
                            name=f"tool.{event.tool_name or 'unknown'}",
                            kind=SpanKind.TOOL,
                            parent_span_id=state.root_span_id,
                            status=SpanStatus.ERROR if failed else SpanStatus.OK,
                            started_at=started_at,
                            ended_at=event.occurred_at,
                            attributes={
                                "turn": event.turn,
                                "tool_name": event.tool_name or "unknown",
                                "error_type": event.error_type,
                            },
                        )
                    )
                return

            if event.event_type in (
                AgentEventType.RUN_COMPLETED,
                AgentEventType.RUN_FAILED,
            ):
                failed = event.event_type == AgentEventType.RUN_FAILED
                for turn in tuple(state.model_starts):
                    self._finish_model(
                        event.run_id, state, turn, event.occurred_at,
                        SpanStatus.ERROR, event.error_type,
                    )
                for (turn, tool_name), starts in tuple(state.tool_starts.items()):
                    for started_at in starts:
                        self.store.append(
                            TraceSpan.create(
                                trace_id=event.run_id,
                                name=f"tool.{tool_name}",
                                kind=SpanKind.TOOL,
                                parent_span_id=state.root_span_id,
                                status=SpanStatus.ERROR,
                                started_at=started_at,
                                ended_at=event.occurred_at,
                                attributes={
                                    "turn": turn,
                                    "tool_name": tool_name,
                                    "error_type": event.error_type or "RunTerminated",
                                },
                            )
                        )
                self.store.append(
                    TraceSpan(
                        trace_id=event.run_id,
                        span_id=state.root_span_id,
                        name="agent.run",
                        kind=SpanKind.AGENT,
                        status=SpanStatus.ERROR if failed else SpanStatus.OK,
                        started_at=state.started_at,
                        ended_at=event.occurred_at,
                        attributes=(
                            ("error_type", event.error_type),
                        ) if event.error_type else (),
                    )
                )
                self._active.pop(event.run_id, None)

    def _finish_model(
        self,
        run_id: str,
        state: _ActiveAgentTrace,
        turn: int | None,
        ended_at: str,
        status: SpanStatus,
        error_type: str | None,
    ) -> None:
        if turn is None:
            return
        started_at = state.model_starts.pop(turn, None)
        if started_at is None:
            return
        attributes: dict[str, Scalar] = {"turn": turn}
        if error_type:
            attributes["error_type"] = error_type
        self.store.append(
            TraceSpan.create(
                trace_id=run_id,
                name="model.complete",
                kind=SpanKind.MODEL,
                parent_span_id=state.root_span_id,
                status=status,
                started_at=started_at,
                ended_at=ended_at,
                attributes=attributes,
            )
        )
