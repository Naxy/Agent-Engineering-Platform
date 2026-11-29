# Observability · Structured Logging Foundation V1

本阶段建立基于 Python 标准库的结构化日志基础，并将 Agent、Task Execution 与 AgentWorker 的关键生命周期事件统一为结构化 LogRecord 字段。

## 使用方式

```python
import logging

from agent_engineering import log_context, log_event

logger = logging.getLogger("my-agent-service")

with log_context(run_id="run-123", trace_id="trace-123"):
    log_event(
        logger,
        logging.INFO,
        "tool.execution.completed",
        tool_name="lookup",
        duration_ms=18.4,
        status="ok",
    )
```

事件类型作为日志 message，同时作为 `event_type` LogRecord 属性。允许的字段包括 run/trace/plan/task/worker IDs、tool name、turn、duration、status、error type、fencing token 和上下文计数。日志后端可以基于 LogRecord 属性接入 JSON formatter；库本身不安装或配置 Handler，也不强制输出格式。

## 生命周期接入

- Agent 将生命周期事件以 DEBUG 级别写入结构化日志。
- TaskExecutionEngine 在每次执行尝试结束时记录 task ID、plan ID、worker ID、fencing token、状态和耗时。
- AgentWorker 在每次 resume 尝试结束时记录 run ID、worker ID、fencing token 和状态。
- 原有 TraceStore 与 Agent event handler 行为保持独立。

## 隐私与可靠性

字段采用 allowlist；未知字段和 prompt、message、content、input、output、arguments、result、credentials、email、phone 等敏感字段会被省略。字符串长度受限，非有限浮点数不会进入日志。调用方仍应避免把业务正文或秘密放入允许字段。

`log_context` 使用 ContextVar，并通过 context manager 恢复先前上下文，避免并发线程/异步任务之间共享可变全局状态。ContextVar 不会自动跨任意新建线程传播；需要显式传递上下文时由调用方负责。

日志写入异常 fail-open，不改变 Agent / Task / Worker 执行结果。日志库不配置全局 logger、handler、formatter 或 level。生产环境应由宿主应用配置采集、格式化、访问控制、保留和删除策略。

## 边界

本阶段不提供 OpenTelemetry exporter、集中式日志后端、指标聚合、自动 trace-parent propagation、日志采样或保留策略。结构化日志不是审计日志，也不构成 exactly-once 或安全授权机制。
