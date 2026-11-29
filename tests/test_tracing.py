import pytest

from agent_engineering.tracing import (
    InMemoryTraceStore,
    SpanKind,
    SpanStatus,
    SQLiteTraceStore,
    TraceConflict,
    TraceSpan,
)


def _span(**overrides):
    values = {
        "trace_id": "trace-1",
        "name": "agent.run",
        "kind": SpanKind.AGENT,
        "status": SpanStatus.OK,
        "started_at": "2026-11-29T10:00:00+00:00",
        "ended_at": "2026-11-29T10:00:01+00:00",
        "attributes": {"turn": 2, "api_key": "never-store-me", "tool_name": "search"},
    }
    values.update(overrides)
    return TraceSpan.create(**values)


def test_span_creation_generates_id_and_redacts_sensitive_attributes():
    span = _span()
    assert span.span_id
    assert dict(span.attributes) == {
        "api_key": "[REDACTED]",
        "tool_name": "search",
        "turn": 2,
    }
    assert span.duration_ms == 1000


def test_span_rejects_invalid_timestamps_and_self_parent():
    with pytest.raises(ValueError, match="timezone"):
        _span(started_at="2026-11-29T10:00:00")
    with pytest.raises(ValueError, match="earlier"):
        _span(ended_at="2026-11-29T09:59:59+00:00")
    with pytest.raises(ValueError, match="own parent"):
        TraceSpan(
            trace_id="trace-1",
            span_id="same",
            name="invalid",
            parent_span_id="same",
        )


def test_span_rejects_non_scalar_attributes():
    with pytest.raises(TypeError, match="scalar"):
        _span(attributes={"nested": {"unsafe": True}})


def test_in_memory_store_orders_spans_and_rejects_duplicate_ids():
    store = InMemoryTraceStore()
    first = _span(name="first", started_at="2026-11-29T10:00:01+00:00")
    second = _span(name="second", started_at="2026-11-29T10:00:00+00:00")
    store.append(first)
    store.append(second)
    assert [span.name for span in store.get_trace("trace-1")] == ["second", "first"]
    with pytest.raises(TraceConflict):
        store.append(first)


def test_sqlite_store_round_trips_spans_and_redacts_sensitive_values(tmp_path):
    store = SQLiteTraceStore(tmp_path / "traces.db")
    span = _span()
    store.append(span)
    restored = SQLiteTraceStore(tmp_path / "traces.db").get_trace("trace-1")
    assert restored == (span,)
    assert dict(restored[0].attributes)["api_key"] == "[REDACTED]"


def test_trace_store_returns_empty_for_unknown_trace(tmp_path):
    assert SQLiteTraceStore(tmp_path / "traces.db").get_trace("missing") == ()



def test_fencing_token_is_retained_as_non_secret_coordination_metadata() -> None:
    span = TraceSpan.create(
        trace_id="trace-fencing",
        name="task.execute",
        attributes={"fencing_token": 7, "api_token": "do-not-store"},
    )

    assert dict(span.attributes) == {
        "api_token": "[REDACTED]",
        "fencing_token": 7,
    }
