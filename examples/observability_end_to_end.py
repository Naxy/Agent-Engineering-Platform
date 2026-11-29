"""Run a local, deterministic Agent + Task observability walkthrough.

From the repository root after installing the package:
    python -m pip install -e ./agent_python
    python examples/observability_end_to_end.py

No API key, network access, or external side effects are required.
"""

from __future__ import annotations

import json
import logging
import tempfile
from pathlib import Path
from collections.abc import Sequence
from typing import Any

from agent_engineering import (
    Agent,
    InMemoryMetricsRecorder,
    InMemoryTraceStore,
    Message,
    Task,
    TaskExecutionEngine,
    TaskPlan,
    ToolCall,
    correlation_context,
)
from agent_engineering.task_execution_store import SQLiteTaskExecutionStore
from agent_engineering.tools import FunctionTool, ToolRegistry


class DemoProvider:
    """A deterministic provider that calls one local tool, then finishes."""

    def __init__(self) -> None:
        self._calls = 0

    def complete(
        self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
    ) -> Message:
        self._calls += 1
        if self._calls == 1:
            return Message(
                role="assistant",
                tool_calls=(
                    ToolCall(
                        id="demo-call-1",
                        name="format_greeting",
                        arguments={"name": "Observability"},
                    ),
                ),
            )
        return Message(
            role="assistant",
            content="The local greeting tool completed successfully.",
        )


class DemoTaskExecutor:
    def execute(self, task: Task, context: Any) -> str:
        # A deterministic local computation; no network or external writes.
        return f"Completed {task.task_id} with idempotency key {context.idempotency_key}"


class JsonEventFormatter(logging.Formatter):
    """Print only approved diagnostic fields; never serialize arbitrary LogRecord data."""

    _FIELDS = (
        "event_type",
        "correlation_id",
        "trace_id",
        "run_id",
        "plan_id",
        "task_id",
        "worker_id",
        "tool_name",
        "status",
        "task_status",
        "duration_ms",
    )

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "level": record.levelname,
            "event": record.getMessage(),
        }
        for field in self._FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonEventFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)


def run_agent_demo(
    trace_store: InMemoryTraceStore, metrics: InMemoryMetricsRecorder
) -> str:
    registry = ToolRegistry()
    registry.register(
        FunctionTool(
            name="format_greeting",
            description="Format a friendly greeting.",
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
                "additionalProperties": False,
            },
            handler=lambda name: f"Hello, {name}!",
        )
    )
    agent = Agent(
        provider=DemoProvider(),
        tools=registry,
        system_prompt="Use the available local tool, then provide a short confirmation.",
        trace_store=trace_store,
        metrics_recorder=metrics,
    )
    with correlation_context(correlation_id="observability-demo"):
        result = agent.run_with_result("Please greet the observability demo.")
    print(f"\nAgent run_id: {result.run_id}")
    print(f"Agent output: {result.output}")
    return result.run_id


def run_task_demo(
    trace_store: InMemoryTraceStore, metrics: InMemoryMetricsRecorder
) -> str:
    plan_id = "demo-task-plan"
    with tempfile.TemporaryDirectory(prefix="agent-observability-") as directory:
        database = Path(directory) / "tasks.sqlite3"
        store = SQLiteTaskExecutionStore(database)
        plan = TaskPlan(
            plan_id=plan_id,
            goal="Demonstrate one safe local task execution.",
            tasks=(
                Task(
                    task_id="local-check",
                    title="Run local check",
                    description="Perform a deterministic in-process computation.",
                    acceptance_criteria=("Return a non-empty completion result.",),
                ),
            ),
        )
        store.save(plan)
        engine = TaskExecutionEngine(
            store,
            store,
            DemoTaskExecutor(),
            trace_store=trace_store,
            metrics_recorder=metrics,
        )
        with correlation_context(
            correlation_id="observability-demo",
            trace_id=plan_id,
            plan_id=plan_id,
        ):
            claim = engine.claim_next(plan_id, owner_id="demo-worker")
            if claim is None:
                raise RuntimeError("demo task was not claimable")
            result = engine.execute_claim(claim)
        print(f"\nTask plan_id: {plan_id}")
        print(f"Task status: {result.task.status.value}")
        print(f"Task result: {result.task.result}")
    return plan_id


def main() -> None:
    configure_logging()
    traces = InMemoryTraceStore()
    metrics = InMemoryMetricsRecorder()

    print("=== Agent execution ===")
    run_id = run_agent_demo(traces, metrics)

    print("\n=== Task execution ===")
    plan_id = run_task_demo(traces, metrics)

    print("\n=== Trace summary ===")
    for trace_id in (run_id, plan_id):
        spans = traces.get_trace(trace_id)
        print(f"trace_id={trace_id} span_count={len(spans)}")
        for span in spans:
            print(
                json.dumps(
                    {
                        "name": span.name,
                        "kind": span.kind.value,
                        "status": span.status.value,
                        "parent_span_id": span.parent_span_id,
                        "duration_ms": span.duration_ms,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )

    print("\n=== Metrics summary (IDs intentionally absent) ===")
    for point in metrics.snapshot():
        print(
            json.dumps(
                {
                    "name": point.name,
                    "kind": point.kind.value,
                    "value": point.value,
                    "labels": dict(point.labels),
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )

    print(
        "\nDemo complete. Trace/logs carry diagnostic IDs; metric labels remain "
        "low-cardinality and contain no run/trace/plan/task/worker IDs."
    )


if __name__ == "__main__":
    main()
