# Observability · Task and Worker Trace Correlation V1

本阶段把 Task Execution Engine 与 AgentWorker 的执行生命周期纳入现有 TraceStore。功能均为可选注入，不配置时保持原行为。

## Task Execution

```python
trace_store = SQLiteTraceStore("traces.db")
engine = TaskExecutionEngine(
    plan_store,
    lease_store,
    executor,
    trace_store=trace_store,
)
```

每次 `execute_claim` 结束时写入 `task.execute` Span：

- trace_id 使用 task plan ID
- 记录 plan_id、task_id、worker_id、fencing_token 和最终 task_status
- 记录成功/失败状态与执行起止时间
- 不记录 task description、executor result 或外部请求/响应正文

## Agent Worker

```python
worker = AgentWorker(
    agent,
    worker_lease_store,
    owner_id="worker-01",
    trace_store=trace_store,
)
worker.resume(run_id)
```

每次成功获取 Worker lease 后，都会写入 `worker.resume` Span：

- trace_id 使用 Agent run ID，可与同一 run 的 Agent spans 一起查询
- 记录 run_id、worker_id 和 fencing_token
- Worker span 当前是独立 root span，不宣称与 Agent root span 存在 parent-child 关系

## 安全与可靠性边界

只记录标识符、状态和 fencing metadata，不记录 prompt、message、task description、task result 或业务 payload。TraceStore 写入失败只产生 warning，不改变任务或 Worker 执行结果。

Span 在执行尝试结束时写入；进程崩溃可能导致中断尝试没有 Span。Task trace 使用 plan ID，Worker / Agent trace 使用 run ID；二者之间需要应用层 correlation ID 才能跨域关联。SQLiteTraceStore 仍是单机持久化。该能力不改变 at-least-once 语义，外部副作用仍需稳定幂等键、下游 fencing 校验或 reconcile。
