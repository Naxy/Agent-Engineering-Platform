# Phase 8 · Multi-Agent 协作基础

宿主提供一个 TaskPlan、每个任务的角色分配和角色注册表。任务依赖表达交接关系。
运行器使用 SQLite 任务引擎领取和提交任务，独立任务可以在每个协调器的并发
上限内执行。输出按计划中的任务顺序汇总，保留已提交结果、失败诊断和被阻塞的任务 ID。

## 离线示例

```powershell
python -m pip install -e ".[dev]"
python examples/multi_agent_end_to_end.py
python -m pytest -q tests/test_multi_agent.py
```

示例使用假模型，在临时 SQLite 数据库中并行运行两个研究任务，然后将两份已提交
的结果传给审阅角色。提交、执行、读取报告分别使用重新打开数据库的协调器。
示例输出 JSON 报告，退出时清理临时文件。

## 执行与恢复

- `submit(plan, assignments)` 在同一个 SQLite 事务内保存计划与角色绑定，返回
  执行 ID。提交阶段只登记任务，尚未调用角色。
- `resume(execution_id)` 使用已保存的计划和角色分配领取可用任务。其它进程持有任务时，
  会返回 `in_progress`，宿主可以稍后用同一数据库和执行 ID 继续。
- `load_report(execution_id)` 只读取已提交的任务进度，可以使用空角色注册表。
  `run(plan, assignments)` 仍可一次完成提交和执行。
- 执行 ID 由源计划快照和角色分配决定。交换角色分配列表的顺序会得到同一个
  执行 ID。改变角色分配或源计划会开始一次独立执行。角色名称是宿主管理的契约，
  模型或角色指令发生不兼容变化时应使用新角色名称。
- 租约过期后可以重新领取中断的任务，已提交的任务结果会直接复用。单个任务的
  失败会阻塞其依赖链，独立分支仍可完成。运行器适用于允许重试的只读分析工作。
- 每个角色收到当前任务和已提交的直接依赖结果。依赖映射只读。
  `ModelRoleAgent` 每次调用使用独立消息，工具列表为空，并拒绝工具调用响应。
  宿主应为并行调用选择线程安全的 provider，并配置模型超时。
- 单个计划最多 32 个任务，序列化计划及角色分配最多 128 KiB。每个任务结果最多
  16 KiB，交接给一个任务的依赖结果总量最多 64 KiB。并发可配置为每个协调器
  1 至 8 个任务。部署多个协调器时，由宿主统一分配并发额度。

自定义 `DelegatedAgent` 是受信任的宿主代码。协调器提供任务和依赖结果，宿主仍需
控制自定义角色的能力。仓库写入继续经过 Phase 7 的审批和持久化执行边界。

## 本轮实施与兼容性

1. 在任务存储内原子登记不可变输入，继续由原有任务表维护执行状态。
2. 将提交、按 ID 恢复和只读查询分开。读取时核对执行 ID 和持久化的任务定义。
3. 用故障注入验证登记回滚，再用独立进程验证只凭执行 ID 接续过期任务。

上一版的 SQLite 执行已有任务状态。使用原计划和原角色分配调用一次
`submit` 即可补登，已有任务结果会保留。输入和任务定义不匹配，或已登记的
任务状态缺失时，协调器会拒绝恢复。数据库保存计划、角色名称和结果，宿主按
任务数据的访问和保留要求管理存储。

## 运维检查与接管

使用同一数据库和提交时返回的执行 ID。状态查询从一个 SQLite 快照读取任务与
租约，只输出执行状态和聚合计数。

```powershell
python examples/multi_agent_status.py path/to/collaboration.sqlite "multi-agent:v1:<execution-id>"
```

CLI 以只读方式打开现有数据库。执行 ID 未登记时退出码为 1，数据库无法读取时为 2。
应用也可以通过 `load_status(execution_id)` 获取相同状态；详细结果通过
`load_report(execution_id)` 单独读取。

| 字段 | 含义 |
| --- | --- |
| `ready` | 依赖均已完成，可以领取。 |
| `waiting` | 等待尚未完成的依赖。 |
| `leased` | 正在执行且租约仍有效。 |
| `reclaimable` | 原任务处于运行状态，但租约已经过期或缺失。 |
| `blocked` | 至少一个上游任务已失败。 |
| `completed` / `failed` | 已提交结果或失败诊断。 |

进程退出后由替代 worker 使用同一个执行 ID 调用 `resume`。租约到期前可通过
状态查询观察等待；到期后新 worker 持新 fencing token 重新领取任务。旧 token
的提交会被拒绝，已完成的任务结果会被保留。

## 验收

测试覆盖独立任务实际并行、按 DAG 交接、模型工具调用拒绝、结果和依赖字节限额、
失败分支阻塞、原子提交回滚、按 ID 查询、旧执行补登，以及任务定义不一致检测。
进程级测试覆盖活租约竞争、进程终止、过期接管和旧 token 拒绝。CLI 测试覆盖只读打开、
缺失数据库和诊断输出的数据边界。


## Host-owned structured role result contracts (M8.1)

M8.1 adds an optional result contract per registered host role. The contract is supplied when the host constructs `MultiAgentCoordinator`; it is not accepted from the JSON caller. A contract declares a stable name/version, required and optional top-level fields, field types, additional-field policy and a result byte limit.

For a contracted role, the coordinator:
1. Includes the contract definition in the model role's system instruction.
2. Parses the returned JSON object, rejects duplicate keys and non-finite numbers, checks required/unknown fields and declared field types, and canonicalizes the JSON.
3. Fails the role task before committing a result if validation fails. Existing DAG semantics then block dependent tasks from being released.
4. Persists the exact contract definition in the immutable task-plan registration payload. It participates in the execution ID; a restarted host must provide the same contract to resume. A changed contract creates a new execution identity rather than silently changing an in-flight run.

Roles without a configured contract keep the existing text-result behavior and old registrations without a `contracts` field remain resumable. The initial contract validator intentionally covers bounded top-level object fields; nested JSON Schema, semantic review and automatic role negotiation are not part of M8.1.

See [V1.2 Roadmap](../V1.2_ROADMAP.md) and [M8.1 Role Result Contracts](role-result-contracts.md).


## M8.1 completion and M8.2 integration

M8.1 was merged in PR #187 (squash commit `59a7c09`). The exact tested PR head `e0bcab2` passed Python Quality (996 passed / 15 skipped; Ruff clean), Spring Host Quality and Windows Coding Agent Acceptance.

M8.2 adds `EngineeringHandoffCoordinator` over the M8.1 contracts and existing M7 Coding Agent:
- The host persists a three-stage Planner → Engineer → Reviewer DAG.
- Planner publishes the validated M7 `CodingPlanProposal`, including task dependencies, proposed write scopes and permitted validation profiles.
- Engineer is a narrow adapter back to `CodingAgentOrchestrator.execute`; it requires a `PlanApproval` that validates against the exact proposal fingerprint. No role gets filesystem, shell, patch applier or validation-runner capabilities directly.
- Reviewer receives bounded structured execution evidence and returns a recommendation only. It cannot create approval or perform final human disposition.
- Role contracts and a host handoff policy version are part of the Multi-Agent execution identity.
- Submission persists the DAG but performs no code write. Resume requires the exact approval; status/report inspection does not execute roles.

Implementation and acceptance are tracked in [Issue #188](https://github.com/Naxy/Agent-Engineering-Platform/issues/188) and [M8.2 design](engineering-task-handoff.md).


## M8.3 initial implementation — durable attempts and evidence

M8.3 is tracked by [Issue #192](https://github.com/Naxy/Agent-Engineering-Platform/issues/192). The active branch is `codex/m8-3-retry-takeover-evidence`.

- `RoleRetryPolicy` is host-owned and immutable: max attempts 1–5, explicit retryable categories, bounded exponential backoff and `replay_safe`. Policies and the deterministic conflict policy participate in immutable task registration and execution identity.
- Retry policies require `SQLiteTraceStore`; attempt-start spans are persisted before role invocation. Finish spans record outcome, category, fencing token, worker, duration and model evidence. A crash after a start event consumes an attempt.
- If an unfinished/successful-but-uncommitted attempt belongs to a non-replay-safe role, takeover fails closed and records `reject_stale_result`; this prevents replaying possible file/network side effects. Replay-safe roles can resume under the newer fencing token within the same persisted budget.
- `TaskExecutionEngine` lease/fencing and `SQLiteTaskExecutionStore` immutable commits remain authoritative. Stale workers cannot overwrite committed task results.
- Model attempts record provider/model, input/output/total/cached/reasoning counts, USD cost when price and usage are available, estimated-vs-exact status and latency. Unknown usage/cost is represented as null; prompts and credentials are not exposed.
- `MultiAgentCoordinator.load_role_evidence` exposes sanitized role attempt/conflict spans without executing work.
