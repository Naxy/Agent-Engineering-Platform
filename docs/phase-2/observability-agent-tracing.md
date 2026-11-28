# Observability · Agent Trace Instrumentation V1

本增量将 Trace Foundation 接入 Agent 的真实执行生命周期。只需向 Agent 注入 `trace_store`，无需额外配置 event handler。

## 使用示例

```python
from agent_engineering import Agent, SQLiteTraceStore

trace_store = SQLiteTraceStore("traces.db")
agent = Agent(
    provider=provider,
    tools=tools,
    trace_store=trace_store,
)
result = agent.run_with_result("Check the order status")

for span in trace_store.get_trace(result.run_id):
    print(span.to_dict())
```

## 自动记录内容

- 根 Span：`agent.run`
- 模型子 Span：`model.complete`，按 turn 区分
- 工具子 Span：`tool.<tool_name>`
- 每个子 Span 通过 `parent_span_id` 指向本次 Agent 根 Span
- 成功和失败状态、开始/结束时间，以及可计算的耗时

## 隐私与可靠性

Trace 只记录 run/turn/tool/error 等运行元数据，不记录用户输入、system prompt、模型消息正文、工具参数或工具结果。底层 TraceSpan 仍执行敏感键脱敏和标量限制。

Tracing 是可选的 best-effort 能力：未配置 `trace_store` 时原有行为不变；Trace Store 写入异常会记录 warning，不会中断 Agent。进程崩溃可能留下未闭合 Trace；当前不提供跨进程恢复、Task/Worker 关联或 OpenTelemetry 导出。恢复执行可能在同一 run_id 下产生新的 Agent 根 Span，表示一次新的执行尝试。
