# OpenTelemetry Task Tracing and Metrics

This step extends the optional OpenTelemetry integration with native task
execution spans and SDK metric instruments. Install the optional dependencies:

```bash
python -m pip install -e ".[otel]"
```

## Task lifecycle spans

The task engine emits metadata-only `TaskExecutionEvent` values through an
optional `event_handler`. The callback is best-effort: exceptions are logged
and isolated from task execution, lease renewal, fencing, and finalization.

```python
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

from agent_engineering.integrations.opentelemetry import (
    OpenTelemetryTaskTraceRecorder,
)
from agent_engineering.task_execution import TaskExecutionEngine

tracer_provider = TracerProvider()
tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
task_trace = OpenTelemetryTaskTraceRecorder(tracer_provider)

engine = TaskExecutionEngine(
    plan_store,
    lease_store,
    executor,
    event_handler=task_trace,
)

try:
    claim = engine.claim_next(plan_id, worker_id)
    if claim is not None:
        engine.execute_claim(claim)
finally:
    tracer_provider.force_flush()
    tracer_provider.shutdown()
```

Each claimed task execution is exported as an independent `task.execute`
span. Bounded diagnostic attributes include plan ID, task ID, worker ID, and
fencing token. The adapter does not infer a parent relationship with an Agent
trace from matching IDs or timestamps.

## Metrics

`OpenTelemetryMetricsRecorder` implements the existing
`MetricsRecorder` contract. Counters become OTel Counter instruments and
observations become Histograms. Existing `MetricPoint` validation remains
the boundary for allowed label keys and bounded label values.

```python
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter

from agent_engineering.integrations.opentelemetry import (
    OpenTelemetryMetricsRecorder,
)

reader = PeriodicExportingMetricReader(OTLPMetricExporter())
meter_provider = MeterProvider(metric_readers=[reader])
metrics_recorder = OpenTelemetryMetricsRecorder(meter_provider)

engine = TaskExecutionEngine(
    plan_store,
    lease_store,
    executor,
    metrics_recorder=metrics_recorder,
)

try:
    # Execute tasks as usual.
    ...
finally:
    meter_provider.force_flush()
    meter_provider.shutdown()
```

Duration metrics whose names end in `duration_ms` use the `ms` unit;
other metrics use the dimensionless `1` unit. Instruments are cached by
validated metric name and kind.

## Safety and lifecycle

- The adapters require the optional `otel` extra; core imports remain vendor-neutral.
- Inject SDK providers explicitly. Adapters do not mutate global providers or
  own provider shutdown.
- Task spans contain bounded lifecycle metadata only; task inputs, outputs,
  executor results, prompts, and credentials are not exported.
- Do not add run, trace, plan, task, worker, or user identifiers as metric
  dimensions. The existing metric label allowlist remains authoritative.
- Telemetry failures are best-effort and must not change task outcomes.
- Flush and shut down SDK providers at the application lifecycle boundary.
