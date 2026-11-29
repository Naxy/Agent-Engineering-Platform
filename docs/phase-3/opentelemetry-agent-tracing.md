# OpenTelemetry Agent Trace Integration

The OpenTelemetry integration is optional. Install it with:

```bash
python -m pip install -e ".[otel]"
```

The base package and existing InMemory/SQLite tracing implementations remain
usable without OpenTelemetry installed. Import the adapter only in applications
that install the optional extra:

```python
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

from agent_engineering.agent import Agent
from agent_engineering.integrations.opentelemetry import (
    OpenTelemetryAgentTraceRecorder,
)

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
recorder = OpenTelemetryAgentTraceRecorder(provider)

agent = Agent(
    provider=your_llm_provider,
    tools=your_tool_registry,
    event_handler=recorder,
)

try:
    result = agent.run_with_result("Check the service status")
finally:
    provider.force_flush()
    provider.shutdown()
```

The example intentionally injects a provider and does not mutate the global
OpenTelemetry provider. Configure OTLP endpoint, protocol, headers, resource
attributes, and sampling through the SDK/exporter configuration appropriate to
your deployment. Never put credentials in source control or log exporter
headers.

## Current scope

This first adapter exports native SDK spans for:

- `agent.run`: root span for one in-process Agent run.
- `agent.model_request`: one child span per model request/response.
- `agent.tool_execution`: one child span per tool execution.

Internal run IDs are retained as bounded diagnostic attributes. OpenTelemetry
owns exported trace/span IDs. Agent and task traces remain independent; this
adapter does not create task spans or infer cross-trace parentage from a
correlation ID.

Only bounded lifecycle metadata is exported. Prompts, message bodies, tool
arguments, tool results, credentials, and raw user content are not exported.
The recorder is best-effort and does not own the injected provider's lifecycle.
Applications must explicitly flush and shut down their SDK providers.

Task lifecycle spans and metrics mapping are implemented in
[opentelemetry-task-and-metrics.md](opentelemetry-task-and-metrics.md). The local
OTLP Collector deployment and deterministic end-to-end example are implemented
in [opentelemetry-collector.md](opentelemetry-collector.md). The example can be
used to verify Agent spans, independent Task spans, and exported metrics against
a local Collector.
