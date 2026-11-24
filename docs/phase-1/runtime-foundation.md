# Agent Runtime Foundation

## 目标

在基础 Agent Loop 之上建立可追踪的运行生命周期、工具授权边界、可持久化运行状态、恢复与单机任务调度能力，为后续治理和分布式演进提供稳定边界。本迭代保持轻量，不引入 Web 框架或数据库服务器；队列、Checkpoint、Execution Ledger 和 Worker Lease 使用 Python 标准库 SQLite 实现。

## 当前设计

### 范围说明

Phase 1 提供的是单机/单数据库文件范围内的持久化 Runtime 原型。SQLite 适用于本地开发、验证和受控的单机多进程部署，不等同于多主机分布式协调、高可用队列或生产级任务平台。队列会保存原始用户输入，生产部署前必须明确数据分类、加密、访问控制、保留和删除策略。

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

- `ToolExecutionContext`：以规范化 JSON 编码的 `[run_id, tool_call_id]` 生成 SHA-256 稳定幂等键；不同工具调用不会因参数相同而共享 key。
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

### Worker Lease 与协作式恢复

新增 `agent_engineering.worker`：

- `WorkerLease`：包含 run_id、owner_id、expires_at 和单调递增的 fencing_token。
- `WorkerLeaseStore`：定义 acquire / renew / release / load。
- `InMemoryWorkerLeaseStore`：线程安全的单进程实现。
- `SQLiteWorkerLeaseStore`：使用 `BEGIN IMMEDIATE` 原子获取/续租/释放；多个进程可共享同一个 SQLite 数据库文件。
- `AgentWorker.resume(run_id)`：获取 Run Lease 后调用 Agent Resume，并在后台 heartbeat；正常结束或异常退出时释放租约。
- `Agent.resume(..., run_guard=...)`：在模型请求、工具执行和每次 checkpoint 写入前检查 guard。租约丢失时抛出 `WorkerLeaseLost` / `RunGuardRejected`，不把 Run 错误标记为 FAILED。

示例：

~~~python
from agent_engineering.worker import AgentWorker, SQLiteWorkerLeaseStore

worker = AgentWorker(
    agent,
    SQLiteWorkerLeaseStore("agent-state.db"),
    owner_id="worker-node-01",
    lease_seconds=30,
)
result = worker.resume("run-001")
~~~

租约与限制：

- 同一 run 在租约有效期内只能被一个 owner 获取；租约过期后允许其他 owner 接管，并递增 fencing_token。旧 owner 的 renew/release 会被拒绝。
- Heartbeat 默认每个 lease TTL 的三分之一执行一次；Agent 在关键边界执行协作式 guard 检查。
- 这是基于 SQLite 的本地/共享文件锁协调方案，不是多主机分布式协调服务。不要把 SQLite 数据库放在不保证文件锁语义的网络文件系统上。
- fencing_token 已在 Lease API 暴露，但 Checkpoint Store 和外部业务系统尚未强制校验 token；它目前用于识别新旧 owner，不构成完整的端到端 fencing。
- 同步 Provider 请求或工具 handler 正在执行时无法被强制中断。租约若在调用中丢失，Agent 会在下一个 guard 边界停止；调用本身可能已经产生费用或外部副作用。工具仍必须使用幂等键并提供对账能力。
- Worker Lease 不能替代 Checkpoint 乐观版本校验和 Tool Execution Ledger；三者分别处理 run ownership、状态写入冲突和工具执行去重。

### Run Submission、Persistent Queue 与 Dispatcher

新增 `agent_engineering.queue` 和 `agent_engineering.dispatcher`：

- `RunQueue`：定义 submit / claim / renew / complete / retry / dead_letter / load / list_dead_letters。
- `SQLiteRunQueue`：持久化用户输入、任务状态、attempts、可用时间、claim owner、租约到期时间和 fencing token；使用 `BEGIN IMMEDIATE` 原子领取任务。
- `InMemoryRunQueue`：测试和单进程实验实现。
- `Agent.initialize_run(user_input, run_id=...)`：为队列任务创建初始 RUNNING checkpoint；如果同一 run_id 已有相同输入的 RUNNING checkpoint，则保持幂等；不同输入会被拒绝。
- `RunDispatcher.submit(...)`：提交任务并返回稳定 run_id。
- `RunDispatcher.run_once()`：领取一条任务，初始化或恢复 checkpoint，调用 AgentWorker，成功后完成队列任务。
- `RunDispatcher.run_forever()` / `shutdown()`：轮询处理任务；shutdown 停止领取新任务，不强制中断当前同步执行。
- Queue claim 自身有 heartbeat；长时间 Agent 执行不会因为初始 queue visibility lease 到期而被其他 Dispatcher 重复领取。
- Queue claim 与 Worker Run Lease 分开：前者保护队列任务领取，后者保护同一个 Agent Run 的执行所有权；两者各自 heartbeat。
- Queue claim 的 complete / retry / dead-letter 操作会校验 owner、lease token 和 lease expiry；租约过期后，即使尚未被新 owner 接管，旧 owner 也不能再修改任务状态。

示例：

~~~python
from agent_engineering.dispatcher import RunDispatcher
from agent_engineering.queue import SQLiteRunQueue
from agent_engineering.worker import AgentWorker, SQLiteWorkerLeaseStore

database = "agent-state.db"
queue = SQLiteRunQueue(database)
worker = AgentWorker(agent, SQLiteWorkerLeaseStore(database), owner_id="worker-01")
dispatcher = RunDispatcher(
    queue=queue,
    agent=agent,
    worker=worker,
    owner_id="dispatcher-01",
)
task = dispatcher.submit("Summarize the latest order batch")
outcome = dispatcher.run_once()
~~~

任务状态：

| 状态 | 含义 |
| --- | --- |
| `pending` | 等待执行，或等待延迟重试 |
| `claimed` | 已由 Dispatcher 领取，租约有效 |
| `completed` | Agent 完成且队列状态已提交 |
| `dead` | 超过领取次数，或遇到不可安全自动重试的错误；进入 Dead Letter Queue |

恢复与重试策略：

- Dispatcher 在领取任务后先检查 Agent Checkpoint。无 checkpoint 时初始化；RUNNING 时恢复；COMPLETED 时直接修复队列状态；FAILED 时进入 DLQ。
- Dispatcher/Worker 的暂时租约冲突或租约丢失属于可安全重新排队的情况，按 retry delay 重试，并受 max_attempts 限制。
- Provider、工具业务异常、ToolOutcomeUnknown 和 ToolExecutionPreviouslyFailed 不自动盲目重试，进入 DLQ 等待人工核对。Agent Checkpoint 可能已经是 FAILED，不能简单清空队列状态后重放。
- 进程崩溃时，队列 claim 租约到期后任务可再次领取；若 Agent Checkpoint 仍为 RUNNING，则由 AgentWorker 恢复。若 checkpoint 已 COMPLETED，则 Dispatcher 将队列修复为 completed。
- `list_dead_letters()` 提供 DLQ 查询入口；V1 不提供自动 redrive。人工处理前必须核对 Agent Checkpoint 与 Tool Execution Ledger，不能把外部副作用未知的任务直接重放。
- Queue claim heartbeat 与 Worker Lease heartbeat 分别续租；Agent 执行期间通过 cooperative run guard 检查两种所有权。同步模型/工具调用无法被强制中断。

安全和部署边界：

- Queue 会持久化原始 user_input。生产使用前应评估数据分类、加密、访问控制、保留期限和清理策略；不要把敏感业务数据直接写入未加密 SQLite 文件。
- SQLite Queue、Checkpoint、Execution Ledger 和 Worker Lease 建议使用同一个本地 SQLite 文件，以便在单机多进程范围内共享状态；不要将其当作跨主机协调服务。
- SQLite 不提供多主机高可用协调；网络文件系统锁语义未经验证时不得用于多机 Worker 集群。
- V1 是同步单任务 Dispatcher；尚无异步并发执行、优先级、公平调度、队列分区、速率限制、自动 DLQ redrive、管理 API 或集群级监控。

### 可观测性与故障隔离

- 事件不默认携带用户输入、工具参数或工具结果。
- 事件回调异常会被记录为 warning，但不会改变 Agent 的执行结果。
- 工具执行失败会生成 `tool.execution.failed` 事件，并将错误信息作为 tool message 返回模型。
- Provider 或 Agent 主循环异常会生成 `run.failed` 事件，然后原样向调用方抛出异常。
- 工具日志只记录 run_id、轮次、工具名、耗时和异常类型。

## 当前边界与恢复语义

这仍不是生产级任务执行平台：

- `Agent.resume(run_id)` 提供基础恢复入口；`AgentWorker` 和 SQLite Worker Lease 提供共享数据库范围内的协作式单 owner 恢复。
- Checkpoint 同时保存规范化 messages 与可选 provider_state。OpenAI Responses Provider 的 state schema 当前为版本 1；其他 Provider 如需恢复私有 continuation state，必须实现兼容的 export/import。
- Tool Execution Ledger 会在执行前持久化 RUNNING，在得到结果后持久化 SUCCEEDED，再写入 Agent message/checkpoint。恢复时若 Ledger 已有 SUCCEEDED 记录，会复用结果而不再次执行工具。
- 如果进程在工具执行期间崩溃，Ledger 留下 RUNNING；恢复会抛出 `ToolOutcomeUnknown` 并保持 Agent Run 为 RUNNING，不会盲目重放。操作者必须先向外部系统核对结果，再调用 Ledger 的状态转换能力完成对账。
- 工具明确失败会记录 FAILED；恢复不会自动重试，避免把不确定的外部副作用当成安全重试。
- 不承诺 exactly-once。Ledger 只能保证本地执行记录与 Agent 恢复行为；外部系统副作用必须由工具通过传入的稳定 idempotency key 实现幂等，或提供可查询/对账接口。
- SQLite 适合本地持久化，不是分布式锁、集群协调或高可用存储。
- Queue/Dispatcher V1 仍为同步单任务轮询；没有优先级、公平调度、异步并发、取消信号、强制工具超时或执行沙箱。
- allowlist 是工具名称级别的基础控制，不等于参数级授权、用户/租户 RBAC 或高风险操作人工审批。
- 默认 InMemoryExecutionLedger 只在当前进程内有效。跨进程恢复必须显式注入 SQLiteExecutionLedger，并在运行和恢复时使用同一数据库文件。
- SQLite Ledger 与 Checkpoint Store 可使用同一 SQLite 文件，但目前分别提交事务；外部副作用不可能纳入 SQLite 事务。
- Worker Lease 目前依赖 SQLite 共享文件，不是多主机分布式协调；fencing_token 尚未由 Checkpoint Store 或外部资源强制验证。
- Provider 请求仍为同步 HTTP 调用，重试、熔断、流式响应和 Token 统计尚未实现。

## 验收标准

1. 每次运行有唯一 run_id，运行结果与生命周期事件可关联。
2. Checkpoint 状态可序列化并在内存/SQLite Store 中 round-trip。
3. 乐观版本校验能拒绝 stale writes。
4. 自动化测试覆盖消息与 ToolCall 状态的持久化、版本递增和冲突。
5. pytest 与 Ruff 检查通过。
6. `Agent.resume(run_id)` 能恢复 RUNNING checkpoint，恢复 Provider state，并跳过已经持久化的工具结果。
7. 故障注入测试覆盖模型响应后中断、部分工具结果已落盘，以及已完成/不存在运行的拒绝策略。
8. Lease 测试覆盖互斥获取、续租、过期接管、fencing token 递增、SQLite 重建和 Agent heartbeat/guard。
9. Queue 测试覆盖幂等提交、并发单一领取者、visibility lease heartbeat、过期接管、重试预算和 DLQ。
10. Dispatcher 测试覆盖提交执行、从已完成 Checkpoint 修复队列状态、Worker 租约冲突重试、错误进入 DLQ、长任务 Queue heartbeat 和 graceful shutdown。


## Provider continuation state

`AgentRunState` now includes a versioned `provider_state` JSON object. Providers may implement optional `export_state()` and `import_state(state)` methods. The Agent captures `export_state()` at each checkpoint; providers without this extension remain compatible and store an empty object. `OpenAIResponsesClient` exports its call-id-to-raw-output-items cache (schema version 1), including reasoning and function-call items required to continue a tool-calling turn, and validates the version and shape when restoring it.

This is a versioned persistence primitive. `Agent.resume(run_id)` loads the checkpoint and calls `import_state()` before continuing. Tool Execution Ledger adds a durable decision point around each tool call; ambiguous RUNNING records are surfaced for reconciliation instead of being replayed automatically.
