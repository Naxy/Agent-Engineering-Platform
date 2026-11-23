# Agent Runtime Foundation

## 目标

在基础 Agent Loop 之上建立可追踪的运行生命周期和工具授权边界，为后续 State、Checkpoint、恢复、调度和治理能力提供稳定边界。本迭代保持轻量，不引入 Web 框架、数据库或任务队列。

## 当前设计

### 运行入口

- `Agent.run(user_input) -> str` 保持兼容，适合简单同步调用。
- `Agent.run_with_result(user_input) -> AgentRunResult` 返回运行结果和基本计数。
- 每次运行生成独立 UUID `run_id`。
- `AgentRunResult` 当前包含 `run_id`、`output`、`turns` 和 `tool_calls`。

### 生命周期事件

通过构造函数注入 `event_handler: Callable[[AgentEvent], None]`。事件类型包括：

- `run.started`
- `model.request.started`
- `model.response.received`
- `tool.call.requested`
- `tool.execution.started`
- `tool.execution.completed`
- `tool.execution.failed`
- `run.completed`
- `run.failed`

每个事件包含 UTC 时间戳和同一运行的 `run_id`；适用时还包含轮次、工具名、耗时或错误类型。可使用 `AgentEventType` 做类型安全的事件分发。

### 工具授权边界

- `Agent(allowed_tools=None)` 默认保持兼容，允许调用当前 Registry 中全部已注册工具。
- 显式传入 `allowed_tools={"lookup", ...}` 后，Provider 只会收到 allowlist 中工具的 Schema。
- 即使模型自行构造了未授权工具调用，执行阶段仍会再次校验并拒绝，不能只依赖模型遵循提示词。
- allowlist 中出现未注册工具时，Agent 初始化立即失败，避免配置拼写错误造成隐性权限缺失。

### 可观测性与故障隔离

- 事件不默认携带用户输入、工具参数或工具结果，避免把业务敏感数据无意扩散到日志/Tracing 系统。
- 事件回调异常会被记录为 warning，但不会改变 Agent 的执行结果。
- 工具执行失败会生成 `tool.execution.failed` 事件，并将错误信息作为 tool message 返回模型；Agent 可以决定是否调整参数或结束任务。
- Provider 或 Agent 主循环异常会生成 `run.failed` 事件，然后原样向调用方抛出异常。
- 工具日志只记录 run_id、轮次、工具名、耗时和异常类型，不记录原始参数及结果。

## 使用示例

~~~python
from agent_engineering.agent import Agent

events = []

agent = Agent(
    provider=provider,
    tools=tool_registry,
    event_handler=events.append,
    allowed_tools={"lookup", "read_file"},
)

# 兼容原有接口
text = agent.run("Check the service status")

# 需要运行元信息时使用新接口
result = agent.run_with_result("Check the service status")
print(result.run_id, result.turns, result.tool_calls, result.output)

for event in events:
    print(event.occurred_at, event.run_id, event.event_type)
~~~

注意：上例中的 `provider` 和 `tool_registry` 由应用初始化并注入。

## 当前边界

这仍然是单进程、同步、内存态 Runtime Foundation，不是生产级任务执行平台：

- 没有 State Store、Checkpoint 或跨进程恢复。
- 没有并发调度、队列、取消信号或幂等执行协议。
- 没有强制工具超时。不能用线程 Future 的等待超时冒充真正终止执行；Python 线程中的任意同步函数无法被安全强杀。
- 没有进程/容器沙箱、网络与文件系统权限隔离。
- allowlist 是工具名称级别的基础控制，不等于参数级授权、用户/租户 RBAC 或高风险操作人工审批。
- 没有持久化审计。
- Provider 请求仍为同步 HTTP 调用，重试、熔断、流式响应和 Token 统计尚未实现。

## 验收标准

1. 每次运行有唯一 run_id。
2. 成功运行返回结构化 AgentRunResult，原 Agent.run() 继续返回字符串。
3. 事件覆盖运行开始、模型请求/响应、工具调用/执行和运行结束/失败。
4. 同一运行产生的事件共享 run_id，并具有 UTC 时间戳。
5. 事件默认不包含原始用户输入、工具参数和工具结果。
6. 事件处理器故障不会导致 Agent 业务执行失败。
7. 超过最大轮数或 Provider 异常时发出 run.failed 事件并向调用方抛出异常。
8. 显式工具 allowlist 同时约束 Provider Schema 暴露和本地执行。
9. pytest 与 Ruff 检查通过。
