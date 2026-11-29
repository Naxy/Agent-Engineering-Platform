# OpenTelemetry Collector: Local End-to-End Verification

This guide connects the optional Agent and Task adapters to a local OpenTelemetry
Collector. The Collector is an independent OTLP boundary: the Python package
does not depend on a vendor backend or embed Collector lifecycle management.

## 1. Start the Collector

From the repository root:

```bash
docker compose -f compose.otel.yaml config
docker compose -f compose.otel.yaml up -d
docker compose -f compose.otel.yaml ps
```

The Compose file pins the contrib distribution version and binds host ports to
loopback only:

| Port | Purpose |
|---|---|
| 4317 | OTLP gRPC receiver |
| 4318 | OTLP HTTP receiver |
| 8889 | Prometheus exporter for received metrics |
| 13133 | Collector health-check extension |

The Collector accepts OTLP on both gRPC and HTTP. It batches incoming telemetry,
prints received traces and metrics through the debug exporter, and exposes
application metrics in Prometheus format. This is a local development setup,
not a hardened production deployment.

## 2. Install and run the deterministic example

```bash
python -m pip install -e ".[otel]"
python examples/opentelemetry_collector_end_to_end.py
```

The example does not call an external model. It runs a deterministic Agent
provider, one local function tool, and one local SQLite-backed task. It exports:

- Agent root, model-request, and tool-execution spans.
- An independent Task execution span.
- Agent and Task counters / duration histograms.

Agent and Task spans intentionally remain separate traces. The example does
not manufacture a parent-child relationship from a shared plan or correlation
identifier.

The script flushes both SDK providers before shutdown. Collector output can be
inspected with:

```bash
docker compose -f compose.otel.yaml logs --follow otel-collector
```

Expected trace evidence includes `agent.run`, `agent.model_request`,
`agent.tool_execution`, and `task.execute`. Metrics should include the
Agent event counter (`agent.events`) and Task execution counter
(`task.executions`); the Prometheus exporter normalizes metric names and
may append type-specific suffixes.

## 3. Inspect metrics and health

- Prometheus exposition: http://127.0.0.1:8889/metrics
- Collector health endpoint: http://127.0.0.1:13133/

To stop the local Collector:

```bash
docker compose -f compose.otel.yaml down
```

## 4. Configuration and safety notes

- The sample uses OTLP/gRPC over an unencrypted loopback connection.
- Do not expose these receiver ports publicly or use this configuration as-is
  across an untrusted network.
- For a remote Collector, configure TLS and authentication, and use a protected
  endpoint. Never commit exporter credentials or authentication headers.
- Only bounded lifecycle metadata is exported. Prompts, message bodies, tool
  arguments/results, task inputs/outputs, and credentials are not exported.
- Metrics dimensions remain constrained by the existing low-cardinality
  `MetricPoint` allowlist; run, trace, plan, task, worker, and user IDs must
  never become metric labels.
- The application owns SDK provider flush and shutdown. The adapters and
  Collector are independently lifecycle-managed.
- The Collector debug exporter writes telemetry to container logs. Avoid
  sending real user or business data to this local demonstration.
