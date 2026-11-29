import pytest

from agent_engineering.tracing import (
    InMemoryTraceStore,
    SQLiteTraceStore,
    TraceSpan,
)


def _span(trace_id: str, span_id: str, started_at: str) -> TraceSpan:
    return TraceSpan(
        trace_id=trace_id,
        span_id=span_id,
        name="agent.run",
        started_at=started_at,
    )


@pytest.mark.parametrize(
    "store_factory",
    [lambda _: InMemoryTraceStore(), lambda path: SQLiteTraceStore(path)],
)
def test_delete_trace_removes_only_requested_trace(store_factory, tmp_path):
    store = store_factory(tmp_path / "traces.db")
    store.append(_span("trace-a", "span-a", "2026-11-29T10:00:00+00:00"))
    store.append(_span("trace-b", "span-b", "2026-11-29T10:00:00+00:00"))

    assert store.delete_trace("trace-a") == 1
    assert store.get_trace("trace-a") == ()
    assert len(store.get_trace("trace-b")) == 1
    assert store.delete_trace("trace-a") == 0


@pytest.mark.parametrize(
    "store_factory",
    [lambda _: InMemoryTraceStore(), lambda path: SQLiteTraceStore(path)],
)
def test_delete_before_uses_timezone_aware_instant(store_factory, tmp_path):
    store = store_factory(tmp_path / "traces.db")
    # 10:30 at +02:00 is 08:30 UTC and is older than the cutoff.
    store.append(_span("old", "old-span", "2026-11-29T10:30:00+02:00"))
    store.append(_span("new", "new-span", "2026-11-29T09:30:00+00:00"))

    assert store.delete_before("2026-11-29T09:00:00+00:00") == 1
    assert store.get_trace("old") == ()
    assert len(store.get_trace("new")) == 1


@pytest.mark.parametrize(
    "store_factory",
    [lambda _: InMemoryTraceStore(), lambda path: SQLiteTraceStore(path)],
)
def test_delete_before_rejects_naive_cutoff_without_mutation(store_factory, tmp_path):
    store = store_factory(tmp_path / "traces.db")
    store.append(_span("trace", "span", "2026-11-29T08:00:00+00:00"))

    with pytest.raises(ValueError, match="timezone"):
        store.delete_before("2026-11-29T09:00:00")

    assert len(store.get_trace("trace")) == 1


def test_trace_metadata_limits_and_dotted_sensitive_keys():
    span = TraceSpan.create(
        trace_id="trace",
        name="agent.run",
        attributes={"api.key": "hidden", "safe": "x" * 400},
    )
    attributes = dict(span.attributes)
    assert attributes["api.key"] == "[REDACTED]"
    assert len(attributes["safe"]) == 256

    with pytest.raises(ValueError, match="128"):
        TraceSpan.create(trace_id="t" * 129, name="agent.run")
