# Agent Runtime Foundation

## 目标

在基础 Agent Loop 之上建立可追踪的运行生命周期、工具授权边界和可持久化运行状态，为后续恢复、调度和治理能力提供稳定边界。本迭代保持轻量，不引入 Web 框架、数据库服务器或任务队列。

## 当前设计

### 运行入口与生命周期

- `Agent.run(user_input) -> str` 保持兼容，适合简单同步调用。
- `Agent.run_with_result(user_input) -> AgentRunResult` 返回运行结果和基本计数。
- 每次运行生成独立 UUID `run_id`。
- `AgentRunResult` 当前包含 `run_id`、`output`、`turns` 和 `tool_calls`。
- 生命周期事件覆盖 run、model request/response 和 tool execution 的开始、完成与失败。

### 工具授权边界

- `Agent(allowed_tools=None)` 默认保持兼容，允许调用当前 Registry 中全部已注册工具。
- 显式传入 `allowed_tools={"lookup", ...}` 后，Provider 只会收到 allowlist 中工具的 Schema。
- 即使模型自行构造了未授权工具调用，执行阶段仍会再次校验并拒绝。
- allowlist 中出现未注册工具时，Agent 初始化立即失败。

### State 与 Checkpoint 基础

新增 `agent_engineering.checkpoint`：

- `AgentRunState`：不可变快照，包含 run_id、status、规范化 messages、current_turn、tool_call_count、output、provider_state、version 和时间戳。
- `CheckpointStore`：定义 `save` / `load` 的存储 Protocol。
- `InMemoryCheckpointStore`：线程安全的内存实现，适合测试和单进程实验。
- `SQLiteCheckpointStore`：基于 Python 标准库 sqlite3 的本地持久化实现，不增加第三方依赖。
- `CheckpointConflict`：通过乐观版本校验拒绝 stale writes，避免旧状态静默覆盖新状态。

示例：

~~~python
from agent_engineering.checkpoint import (
    AgentRunState,
    RunStatus,
    SQLiteCheckpointStore,
)
from agent_engineering.models import Message

store = SQLiteCheckpointStore("agent-checkpoints.db")
state = AgentRunState(
    run_id="run-001",
    status=RunStatus.RUNNING,
    messages=(Message(role="user", content="hello"),),
)
saved = store.save(state)
restored = store.load(saved.run_id)
assert restored == saved
~~~

Agent 构造时可注入 `checkpoint_store`。运行开始、每次模型响应、每个工具结果、运行完成和运行失败都会保存快照。`Agent.resume(run_id)` 可加载 RUNNING 状态，恢复 Provider continuation state，补齐尚未持久化的工具结果，并继续 Agent Loop。仅允许恢复 RUNNING 状态；不存在的 run_id 或已完成/失败的运行会被拒绝。

### Tool Execution Reliability

新增 `agent_engineering.execution`：

- `ToolExecutionContext`：以 `SHA-256(run_id + ":" + tool_call_id)` 生成稳定幂等键；不同工具调用不会因参数相同而共享 key。
- `ToolExecutionRecord` / `ExecutionLedger`：记录工具名、run/tool-call 身份、状态和序列化结果。
- `InMemoryExecutionLedger`：测试/单进程实现。
- `SQLiteExecutionLedger`：持久化实现，支持跨 Agent 实例重建后复用已成功结果。
- `FunctionTool.context_handler`：可选的显式上下文处理入口，接收 `(ToolExecutionContext, arguments)`；旧的 `handler(**arguments)` 签名保持兼容。

状态策略：

| Ledger 状态 | 恢复行为 |
| --- | --- |
| `running` | 抛出 `ToolOutcomeUnknown`，停止自动执行，保留 Run 为 RUNNING |
| `succeeded` | 直接复用持久化的 tool result，不重新调用 handler |
| `failed` | 抛出 `ToolExecutionPreviouslyFailed`，要求人工对账，不自动重试 |

跨进程使用示例：

~~~python
from agent_engineering.execution import SQLiteExecutionLedger

ledger = SQLiteExecutionLedger("agent-state.db")
agent = Agent(
    provider=provider,
    tools=tools,
    checkpoint_store=SQLiteCheckpointStore("agent-state.db"),
    execution_ledger=ledger,
)
~~~

只有通过 `context_handler` 接收幂等键的工具，才能把 key 传递给下游 API/数据库以实现外部幂等。旧 handler 仍受 Ledger 本地去重保护，但若发生外部副作用后进程崩溃，不能据此推断外部系统不会重复执行。

### 可观测性与故障隔离

- 事件不默认携带用户输入、工具参数或工具结果。
- 事件回调异常会被记录为 warning，但不会改变 Agent 的执行结果。
- 工具执行失败会生成 `tool.execution.failed` 事件，并将错误信息作为 tool message 返回模型。
- Provider 或 Agent 主循环异常会生成 `run.failed` 事件，然后原样向调用方抛出异常。
- 工具日志只记录 run_id、轮次、工具名、耗时和异常类型。

## 当前边界与恢复语义

这仍不是生产级任务执行平台：

- `Agent.resume(run_id)` 已提供基础恢复入口，但仍是单进程同步执行模型；尚未实现多 Worker 租约、运行所有权或分布式并发恢复。
- Checkpoint 同时保存规范化 messages 与可选 provider_state。OpenAI Responses Provider 的 state schema 当前为版本 1；其他 Provider 如需恢复私有 continuation state，必须实现兼容的 export/import。
- Tool Execution Ledger 会在执行前持久化 RUNNING，在得到结果后持久化 SUCCEEDED，再写入 Agent message/checkpoint。恢复时若 Ledger 已有 SUCCEEDED 记录，会复用结果而不再次执行工具。
- 如果进程在工具执行期间崩溃，Ledger 留下 RUNNING；恢复会抛出 `ToolOutcomeUnknown` 并保持 Agent Run 为 RUNNING，不会盲目重放。操作者必须先向外部系统核对结果，再调用 Ledger 的状态转换能力完成对账。
- 工具明确失败会记录 FAILED；恢复不会自动重试，避免把不确定的外部副作用当成安全重试。
- 不承诺 exactly-once。Ledger 只能保证本地执行记录与 Agent 恢复行为；外部系统副作用必须由工具通过传入的稳定 idempotency key 实现幂等，或提供可查询/对账接口。
- SQLite 适合本地持久化，不是分布式锁、集群协调或高可用存储。
- 没有并发调度、队列、取消信号、强制工具超时或执行沙箱。
- allowlist 是工具名称级别的基础控制，不等于参数级授权、用户/租户 RBAC 或高风险操作人工审批。
- 默认 InMemoryExecutionLedger 只在当前进程内有效。跨进程恢复必须显式注入 SQLiteExecutionLedger，并在运行和恢复时使用同一数据库文件。
- SQLite Ledger 与 Checkpoint Store 可使用同一 SQLite 文件，但目前分别提交事务；外部副作用不可能纳入 SQLite 事务。
- 尚无 Worker lease、租约过期、分布式并发所有权或自动对账；多个 Worker 同时恢复同一 run 仍不安全。
- Provider 请求仍为同步 HTTP 调用，重试、熔断、流式响应和 Token 统计尚未实现。

## 验收标准

1. 每次运行有唯一 run_id，运行结果与生命周期事件可关联。
2. Checkpoint 状态可序列化并在内存/SQLite Store 中 round-trip。
3. 乐观版本校验能拒绝 stale writes。
4. 自动化测试覆盖消息与 ToolCall 状态的持久化、版本递增和冲突。
5. pytest 与 Ruff 检查通过。
6. `Agent.resume(run_id)` 能恢复 RUNNING checkpoint，恢复 Provider state，并跳过已经持久化的工具结果。
7. 故障注入测试覆盖模型响应后中断、部分工具结果已落盘，以及已完成/不存在运行的拒绝策略。


## Provider continuation state

`AgentRunState` now includes a versioned `provider_state` JSON object. Providers may implement optional `export_state()` and `import_state(state)` methods. The Agent captures `export_state()` at each checkpoint; providers without this extension remain compatible and store an empty object. `OpenAIResponsesClient` exports its call-id-to-raw-output-items cache (schema version 1), including reasoning and function-call items required to continue a tool-calling turn, and validates the version and shape when restoring it.

This is a versioned persistence primitive. `Agent.resume(run_id)` loads the checkpoint and calls `import_state()` before continuing. Tool Execution Ledger adds a durable decision point around each tool call; ambiguous RUNNING records are surfaced for reconciliation instead of being replayed automatically.
