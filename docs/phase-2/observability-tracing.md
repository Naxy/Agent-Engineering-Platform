# Observability · Trace Foundation V1

本增量建立 Trace 的基础数据模型和本地持久化能力，为后续 Agent / Model / Tool / Task 运行链路埋点提供统一载体。

## 核心模型

- `TraceSpan`：不可变 Span，包含 `trace_id`、`span_id`、`parent_span_id`、名称、类型、状态、起止时间和属性。
- `TraceStore`：统一存储协议。
- `InMemoryTraceStore`：线程安全，适用于测试和本地开发。
- `SQLiteTraceStore`：单机持久化，按 trace 查询并按开始时间排序。

## 最小示例

```python
from datetime import UTC, datetime
from agent_engineering.tracing import (
    SQLiteTraceStore, SpanKind, SpanStatus, TraceSpan,
)

store = SQLiteTraceStore("traces.db")
trace_id = "request-123"
root = TraceSpan.create(
    trace_id=trace_id,
    name="agent.run",
    kind=SpanKind.AGENT,
    status=SpanStatus.OK,
    started_at=datetime.now(UTC).isoformat(),
    ended_at=datetime.now(UTC).isoformat(),
    attributes={"turn": 2, "tool_name": "lookup"},
)
store.append(root)
for span in store.get_trace(trace_id):
    print(span.to_dict())
```

## 隐私与边界

属性仅接受标量；字符串最多保留 256 个字符。敏感键（如 token、secret、prompt、message、content、input、output、arguments、result、email、phone）对应的值会被替换为 `[REDACTED]`。这属于纵深防御：调用方仍不应把原始提示词、消息正文、工具参数或结果放入属性。

当前版本只提供模型和存储，不自动创建 Span、不接入 Agent/Task/Tool 生命周期、不导出 OpenTelemetry，也没有保留期清理策略。SQLite 适用于单机持久化，不是多主机分布式追踪后端。
