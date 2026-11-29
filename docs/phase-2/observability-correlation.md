# Observability · Correlation Context V1

本增量统一 Structured Logging 的上下文载体，并提供显式跨线程传播能力。

## 使用

```python
from concurrent.futures import ThreadPoolExecutor
from agent_engineering import correlation_context, submit_with_correlation_context
from agent_engineering.structured_logging import log_event

with correlation_context(correlation_id="request-123", trace_id="run-456", run_id="run-456"):
    # 当前线程中的 log_event 自动附加这些 allowlisted 字段
    log_event(logger, logging.INFO, "request.started")
    with ThreadPoolExecutor() as executor:
        future = submit_with_correlation_context(
            executor, log_event, logger, logging.INFO, "worker.started"
        )
        future.result()
```

`log_context` 与 `correlation_context` 使用同一 ContextVar scope，支持嵌套并在退出时恢复。上下文只接受明确 allowlist 中的 ID 和有限元数据；未知字段、空字符串、超长字符串和非预期类型不会传播。

## ID 语义

- Agent run 与 Agent/Worker trace 使用 `run_id` 作为 `trace_id`。
- Task execution trace 使用 `plan_id` 作为 `trace_id`，并保留 `task_id`、`worker_id` 作为 span/log metadata。
- 若应用需要跨 Agent run 与 Task plan 做业务级关联，可在入口处绑定同一个 `correlation_id`；SDK 不猜测或自动合并不同 ID 命名空间。
- Trace 的 `span_id` / `parent_span_id` 仍属于 span 层级标识；本版本不伪造跨 trace parent-child 关系。

## Metrics 边界

Correlation IDs 不作为 metric labels。Metrics label allowlist 保持低基数（event/tool/status/error/task_status）；run_id、trace_id、plan_id、task_id、worker_id、correlation_id 均不得加入 labels。需要逐请求诊断时，通过 logs/traces 查询，不通过高基数 metrics 维度实现。

## 线程传播

Python ContextVar 不会自动传播到新建线程或常见 executor worker。调用方应在提交任务时使用 `submit_with_correlation_context`，它会在提交线程捕获 context，并在 worker 线程执行时恢复该快照。普通 `executor.submit(fn)` 不会获得此保证。不要跨请求复用可变 context 字典；SDK 每次绑定都创建新字典并返回 defensive copy。

## 安全与可靠性

上下文只包含标识符/受限元数据，不应绑定 prompt、messages、tool arguments/results、credentials 或业务 payload。Logging 仍是 best-effort；TraceStore 写入仍遵循各自 recorder 的 fail-open 行为。Correlation context 不构成授权信息，也不改变 task execution 的 at-least-once 语义。
