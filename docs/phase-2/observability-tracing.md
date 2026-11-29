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

当前版本不导出 OpenTelemetry。`TraceStore` 提供 `delete_trace(trace_id)` 与 `delete_before(cutoff)`：前者删除指定 Trace 的全部 Span，后者按 Span 开始时间删除 cutoff 之前的数据；两者返回删除数量。cutoff 必须是带时区的 ISO-8601 时间，SQLite 会按时间点比较不同 UTC offset，删除在单条 SQL 事务中执行。清理是显式调用，不会自动启动后台任务；应用应自行配置保留期、定时执行和备份策略。删除不保证覆盖数据库备份、WAL 文件、文件系统快照或外部导出副本。SQLite 适用于单机持久化，不是多主机分布式追踪后端。
