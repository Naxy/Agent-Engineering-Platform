# ADR-0019：Structured Logging Foundation

- 状态：Accepted
- 日期：2026-11-29

## 背景

Agent、Task Execution 与 AgentWorker 已经产生部分标准库日志，但事件字段不统一，关联字段分散，且缺少集中字段过滤策略。需要一个轻量基础层，为后续 Metrics 和更完整的 Observability 提供一致的日志事件。

## 决策

1. 使用 Python 标准库 logging，不新增第三方依赖。
2. 新增 `structured_logging.py`，通过 LogRecord 的额外属性承载结构化字段；事件类型同时作为 message 和 `event_type`。
3. 对结构化字段采用 allowlist，敏感字段和未知字段默认省略；字符串长度受限，浮点值必须有限。
4. 使用 ContextVar + context manager 提供可选的执行上下文绑定，并确保退出时恢复上下文。
5. Agent 生命周期事件以 DEBUG 级别记录；Task / Worker 执行尝试结束时以 INFO 级别记录。
6. 日志工具不配置全局 Handler、Formatter、Logger level 或输出目的地，由宿主应用决定。
7. 日志写入失败 fail-open，不影响业务执行。

## 后果

- 标准库 LogRecord 可被宿主应用的 JSON formatter、日志采集器或测试 caplog 消费。
- 无需额外依赖，也不改变现有 API 的必需参数。
- 默认 allowlist 降低意外记录业务正文的风险，但不能替代调用方的数据最小化责任。
- ContextVar 适用于当前执行上下文；新建线程不保证自动继承上下文。
- 本 ADR 不定义集中式存储、日志保留、采样、访问控制、OpenTelemetry 导出或 Metrics。
