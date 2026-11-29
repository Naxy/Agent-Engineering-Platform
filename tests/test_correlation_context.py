from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

from agent_engineering.correlation import (
    correlation_context,
    current_correlation_context,
    submit_with_correlation_context,
)
from agent_engineering.structured_logging import log_context, log_event


def test_correlation_context_is_nested_and_restored() -> None:
    with correlation_context(trace_id="trace-1", run_id="run-1"):
        assert current_correlation_context()["trace_id"] == "trace-1"
        with correlation_context(task_id="task-1"):
            nested = current_correlation_context()
            assert nested["run_id"] == "run-1"
            assert nested["task_id"] == "task-1"
        restored = current_correlation_context()
        assert "task_id" not in restored
        assert restored["run_id"] == "run-1"
    assert current_correlation_context() == {}


def test_log_context_and_correlation_context_share_scope(caplog) -> None:
    logger = logging.getLogger("correlation-shared-test")
    caplog.set_level(logging.INFO, logger=logger.name)

    with correlation_context(correlation_id="request-7", trace_id="trace-7"):
        with log_context(task_id="task-7"):
            log_event(logger, logging.INFO, "task.started")

    record = caplog.records[-1]
    assert record.correlation_id == "request-7"
    assert record.trace_id == "trace-7"
    assert record.task_id == "task-7"


def test_submit_with_correlation_context_propagates_to_thread(caplog) -> None:
    logger = logging.getLogger("correlation-thread-test")
    caplog.set_level(logging.INFO, logger=logger.name)

    with ThreadPoolExecutor(max_workers=1) as executor:
        with correlation_context(correlation_id="request-thread", run_id="run-thread"):
            future = submit_with_correlation_context(
                executor, log_event, logger, logging.INFO, "worker.started"
            )
            assert future.result() is True

    record = caplog.records[-1]
    assert record.correlation_id == "request-thread"
    assert record.run_id == "run-thread"


def test_correlation_context_drops_unknown_and_invalid_values() -> None:
    with correlation_context(
        trace_id="trace-safe",
        prompt="must-not-propagate",
        worker_id="w" * 129,
        fencing_token=4,
    ):
        fields = current_correlation_context()

    assert fields == {"trace_id": "trace-safe", "fencing_token": 4}
