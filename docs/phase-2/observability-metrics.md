# Observability · Metrics Foundation V1

本阶段为 Agent、Task Execution 与 AgentWorker 提供厂商无关的数值指标基础。核心 API 不依赖 Prometheus、OpenTelemetry 或其他第三方 SDK。

## API

```python
from agent_engineering import (
    InMemoryMetricsRecorder,
    MetricKind,
    record_metric,
)

metrics = InMemoryMetricsRecorder()
record_metric(metrics, "service.requests", 1, labels={"status": "ok"})
record_metric(
    metrics,
    "service.request.duration_ms",
    12.5,
    kind=MetricKind.OBSERVATION,
)
for point in metrics.snapshot():
    print(point.name, point.kind, point.value, dict(point.labels))
```

- `MetricPoint` 是不可变数值样本，包含名称、类型、数值、UTC 时间戳和标签。
- `MetricKind.COUNTER` 表示非负增量；`MetricKind.OBSERVATION` 表示可用于后续统计分布的数值观测。
- `MetricsRecorder` 是存储/导出适配器 Protocol。
- `InMemoryMetricsRecorder` 提供线程安全的本地记录、快照和清空能力。
- `record_metric` 是 best-effort helper；未配置 recorder 返回 false，后端写入异常被隔离。

## 自动采集

可通过可选的 `metrics_recorder` 注入：

- Agent：每个生命周期事件的计数；带 duration 的模型/工具事件耗时观测；上下文估算 token 数观测。
- TaskExecutionEngine：执行尝试计数（按结果状态）、执行耗时观测。
- AgentWorker：resume 尝试计数（按结果状态）、resume 耗时观测。

不注入 recorder 时保持原行为。Metrics 写入失败不会改变 Agent、Task 或 Worker 的业务执行结果。

## 标签与隐私

允许的标签只有 `event_type`、`tool_name`、`status`、`error_type` 和 `task_status`。run_id、trace_id、plan_id、task_id、worker_id、fencing_token 等不允许作为 metric labels，避免高基数和不必要的数据暴露。标签值限制长度；指标值必须为有限数值。Metrics 不采集 prompt、message、工具参数/结果或业务 payload。

## 边界

V1 只定义指标样本模型、Recorder Protocol 和线程安全内存实现，不提供聚合查询、持久化、Prometheus/OpenTelemetry exporter、直方图桶、采样、告警、仪表盘或 retention policy。生产接入应实现 MetricsRecorder adapter，并由宿主系统配置聚合、访问控制和保留策略。Observation 样本需要后端按名称和标签聚合，不能把单次观测误当作预先聚合的 percentile。
