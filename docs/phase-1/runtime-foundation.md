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
- 不承诺 exactly-once。副作用工具在执行成功、结果 checkpoint 持久化之前发生进程崩溃，恢复后可能重复执行；resume 会跳过已有 tool message 的调用，但无法判断未落盘的外部副作用是否已发生。
- 初期恢复语义应按 at-least-once 设计；副作用工具需幂等或使用 idempotency key。
- SQLite 适合本地持久化，不是分布式锁、集群协调或高可用存储。
- 没有并发调度、队列、取消信号、强制工具超时或执行沙箱。
- allowlist 是工具名称级别的基础控制，不等于参数级授权、用户/租户 RBAC 或高风险操作人工审批。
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

This is a persistence primitive, not yet a public resume API. The next increment must load the checkpoint, call `import_state()` before continuing, and define safe handling for checkpoints taken between individual tool side effects. Do not treat a RUNNING checkpoint as automatically resumable until that work is complete.
