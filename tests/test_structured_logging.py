from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_engineering.structured_logging import log_context, log_event


def test_log_event_exposes_structured_record_fields(caplog) -> None:
    logger = logging.getLogger("structured-test")
    caplog.set_level(logging.INFO, logger="structured-test")

    assert log_event(
        logger,
        logging.INFO,
        "tool.execution.completed",
        run_id="run-1",
        tool_name="lookup",
        duration_ms=12.5,
        status="ok",
    )

    record = caplog.records[-1]
    assert record.event_type == "tool.execution.completed"
    assert record.run_id == "run-1"
    assert record.tool_name == "lookup"
    assert record.duration_ms == 12.5
    assert record.status == "ok"


def test_log_event_omits_sensitive_and_unknown_fields(caplog) -> None:
    logger = logging.getLogger("structured-redaction-test")
    caplog.set_level(logging.INFO, logger="structured-redaction-test")

    log_event(
        logger,
        logging.INFO,
        "agent.run.started",
        run_id="run-2",
        prompt="do not log",
        api_key="secret",
        result="private output",
        arbitrary_payload="not allowed",
    )

    record = caplog.records[-1]
    assert record.run_id == "run-2"
    assert not hasattr(record, "prompt")
    assert not hasattr(record, "api_key")
    assert not hasattr(record, "result")
    assert not hasattr(record, "arbitrary_payload")
    assert "do not log" not in caplog.text
    assert "secret" not in caplog.text


def test_log_context_is_scoped_and_restored(caplog) -> None:
    logger = logging.getLogger("structured-context-test")
    caplog.set_level(logging.INFO, logger="structured-context-test")

    with log_context(run_id="outer"):
        log_event(logger, logging.INFO, "outer.event")
        with log_context(task_id="task-1"):
            log_event(logger, logging.INFO, "inner.event")
        log_event(logger, logging.INFO, "outer.again")

    outer, inner, again = caplog.records
    assert outer.run_id == "outer"
    assert not hasattr(outer, "task_id")
    assert inner.run_id == "outer"
    assert inner.task_id == "task-1"
    assert again.run_id == "outer"
    assert not hasattr(again, "task_id")


def test_log_context_isolated_between_threads(caplog) -> None:
    logger = logging.getLogger("structured-thread-test")
    caplog.set_level(logging.INFO, logger="structured-thread-test")

    def emit(run_id: str) -> None:
        with log_context(run_id=run_id):
            log_event(logger, logging.INFO, "worker.started")

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(emit, ["run-a", "run-b"]))

    assert {record.run_id for record in caplog.records} == {"run-a", "run-b"}


def test_log_event_rejects_invalid_event_type() -> None:
    with pytest.raises(ValueError, match="event_type"):
        log_event(logging.getLogger("structured-invalid-test"), logging.INFO, "")


def test_log_event_fails_open_when_logger_raises() -> None:
    class BrokenLogger(logging.Logger):
        def log(self, level, msg, *args, **kwargs) -> None:
            raise RuntimeError("logging backend unavailable")

    logger = BrokenLogger("broken", logging.INFO)
    assert not log_event(logger, logging.INFO, "agent.run.started", run_id="run-3")
