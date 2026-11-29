"""Send deterministic Agent + Task telemetry through a local OTLP Collector.

Start the Collector first:
    docker compose -f compose.otel.yaml up -d
    python -m pip install -e ".[otel]"
    python examples/opentelemetry_collector_end_to_end.py

The example uses a local deterministic provider and task executor. It does not
call an external LLM or perform external business side effects.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from agent_engineering.agent import Agent
from agent_engineering.integrations.opentelemetry import (
    OpenTelemetryAgentTraceRecorder,
    OpenTelemetryMetricsRecorder,
    OpenTelemetryTaskTraceRecorder,
)
from agent_engineering.metrics import MetricsRecorder
from agent_engineering.models import Message, ToolCall
from agent_engineering.task_execution import TaskExecutionEngine
from agent_engineering.task_execution_store import SQLiteTaskExecutionStore
from agent_engineering.task_planning import Task, TaskPlan
from agent_engineering.tools import FunctionTool, ToolRegistry


class DemoProvider:
    """Deterministic provider: request one local tool, then return a final answer."""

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
                        id="otel-demo-tool-call",
                        name="format_greeting",
                        arguments={"name": "OpenTelemetry"},
                    ),
                ),
            )
        return Message(
            role="assistant",
            content="The local tool completed and telemetry was exported.",
        )


class DemoTaskExecutor:
    def execute(self, task: Task, context: Any) -> str:
        return f"Completed {task.task_id}"


def build_agent(metrics_recorder: MetricsRecorder, tracer_provider: TracerProvider) -> Agent:
    tools = ToolRegistry()
    tools.register(
        FunctionTool(
            name="format_greeting",
            description="Format a greeting locally.",
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
                "additionalProperties": False,
            },
            handler=lambda name: f"Hello, {name}!",
        )
    )
    return Agent(
        provider=DemoProvider(),
        tools=tools,
        system_prompt="Use the local greeting tool, then confirm completion.",
        event_handler=OpenTelemetryAgentTraceRecorder(tracer_provider),
        metrics_recorder=metrics_recorder,
    )


def run_task_demo(
    metrics_recorder: MetricsRecorder,
    tracer_provider: TracerProvider,
) -> str:
    with tempfile.TemporaryDirectory(prefix="agent-otel-") as directory:
        store = SQLiteTaskExecutionStore(Path(directory) / "tasks.sqlite3")
        plan = TaskPlan(
            plan_id="otel-collector-demo-plan",
            goal="Demonstrate one deterministic task execution.",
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
            metrics_recorder=metrics_recorder,
            event_handler=OpenTelemetryTaskTraceRecorder(tracer_provider),
        )
        claim = engine.claim_next(plan.plan_id, owner_id="otel-demo-worker")
        if claim is None:
            raise RuntimeError("demo task was not claimable")
        result = engine.execute_claim(claim)
        if not result.succeeded:
            raise RuntimeError("demo task execution failed")
        print(f"Task execution: {result.task.status.value}")
        return plan.plan_id


def main() -> None:
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4317")
    resource = Resource.create({"service.name": "agent-engineering-platform-demo"})

    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, insecure=True))
    )
    metric_reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(endpoint=endpoint, insecure=True),
        export_interval_millis=1_000,
    )
    meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[metric_reader],
    )
    metrics_recorder = OpenTelemetryMetricsRecorder(meter_provider)

    try:
        agent = build_agent(metrics_recorder, tracer_provider)
        agent_result = agent.run_with_result("Please greet the OpenTelemetry demo.")
        print(f"Agent run: {agent_result.run_id}")
        print(f"Agent output: {agent_result.output}")

        plan_id = run_task_demo(metrics_recorder, tracer_provider)
        print(f"Task plan: {plan_id}")

        trace_flushed = tracer_provider.force_flush()
        metrics_flushed = meter_provider.force_flush()
        if not trace_flushed or not metrics_flushed:
            raise RuntimeError("one or more telemetry providers failed to flush")
        print("Telemetry flush: successful")
        print("Check Collector logs for agent.run, task.execute, and metric exports.")
        print("Prometheus metrics endpoint: http://127.0.0.1:8889/metrics")
    finally:
        tracer_provider.shutdown()
        meter_provider.shutdown()


if __name__ == "__main__":
    main()
