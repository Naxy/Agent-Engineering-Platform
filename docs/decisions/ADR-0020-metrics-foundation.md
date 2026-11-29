# ADR-0020：Metrics Foundation

- 状态：Accepted
- 日期：2026-11-29

## 背景

Trace 与 Structured Logging 已具备基本能力，但还缺少可被指标后端消费的统一数值样本。需要避免在核心 Agent Runtime 中绑定 Prometheus 或 OpenTelemetry SDK。

## 决策

1. 定义不可变 `MetricPoint`，以名称、类型、有限数值、UTC 时间戳和有界标签表达一个样本。
2. 使用 `MetricKind.COUNTER` 表达非负增量，使用 `MetricKind.OBSERVATION` 表达数值观测。
3. 定义 provider-neutral `MetricsRecorder` Protocol；提供线程安全的 `InMemoryMetricsRecorder` 作为测试与本地实现。
4. 通过可选 `metrics_recorder` 注入 Agent、TaskExecutionEngine 和 AgentWorker，不改变现有调用方必需参数。
5. 统一使用 `record_metric` best-effort helper；Recorder 故障不影响业务执行。
6. 标签采用 allowlist，排除运行 ID、任务 ID 等高基数标识符及业务正文。
7. 核心库不配置外部 exporter、聚合后端或全局指标 SDK。

## 后果

- 可在不引入第三方依赖的情况下验证并采集 Agent、Task、Worker 指标。
- 宿主应用可实现 MetricsRecorder，将样本转发给 Prometheus、OTel 或其他监控系统。
- 内存 Recorder 不持久化；进程退出后样本丢失。
- Observation 是原始数值样本，聚合与 histogram bucket 由后端负责。
- 标签 allowlist 降低高基数风险，但调用方仍应控制事件名称和工具名称的取值集合。
