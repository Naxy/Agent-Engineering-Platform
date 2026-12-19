# Agent Engineering Platform

面向 Agent 工程学习、研发自动化与平台化实践的渐进式工程项目。

## 项目目标

通过可运行、可测试、可演进的代码，逐步建设：

1. Agent 基础能力：LLM Client、Message、Tool Calling、Agent Loop。
2. Agent Runtime：任务状态、持久化、Checkpoint、恢复与调度。
3. AI Coding Agent：代码仓库理解、代码修改、测试与审查。
4. Multi-Agent：任务分解、协作、并行执行与结果汇总。
5. Agent Platform：模型网关、工具注册、上下文、评估、可观测性与治理。

## 技术原则

- 平台业务能力优先采用 Java / Spring Boot；Agent 原理验证和 Worker 先采用 Python。
- 先实现最小可理解的核心机制，再引入框架；不把框架当作黑盒。
- 初期采用模块化结构，不提前拆分微服务。
- 默认中文文档与沟通；技术术语、代码标识符保留英文。
- 保持最小依赖，优先标准库；新增依赖必须说明必要性。
- 所有工具执行都必须有明确的输入边界、超时和权限控制；高风险操作需要人工审批。
- 每个阶段都必须有自动化测试、运行说明、设计记录和可验收成果。

## 当前状态

项目目标、V1.0 范围和阶段退出条件见 [项目章程](docs/PROJECT_CHARTER.md) 与 [路线图 V2.0](docs/ROADMAP_V2.md)；开发门禁和防偏离规则见 [项目治理规范](docs/PROJECT_GOVERNANCE.md)。实时阶段、活动 PR、技术债和下一步只维护在 [项目状态](docs/PROJECT_STATUS.md)。当前 V1.2 / M8 顺序实施路线见 [V1.2 路线图](docs/V1.2_ROADMAP.md)；M8.4 对照验收协议见 [M8.4 比较验收](docs/phase-8/m8-4-comparison.md)。 M6 验收进度见 [V1.0 产品验收记录](docs/m6-product-acceptance.md)，Agent Console 预算配置、备份恢复与回滚边界见 [预算运行手册](docs/agent-console-budget.md)。

[Phase 11 路线](docs/phase-11/README.md) · [本地验收基线](docs/phase-11/acceptance-baseline.md)
## 已实现能力

- Phase 7.1（已完成）：本地只读 Repository Workspace、WorkspacePolicy 路径边界/敏感路径排除/文件大小与搜索结果上限，以及 list/read/search 工具；本切片不提供文件写入或进程执行。Git status/diff 将在明确的受限 Git 读取适配器中实现，不通过通用 shell 暴露。
- Phase 7.2：复用 TaskPlan DAG 的 CodingPlanPlanner、host-owned write-path 与 validation-profile policy、plan fingerprint，以及只能缩小权限范围的显式人工审批记录；本切片不执行代码修改或验证命令。
- Phase 7.3–7.5：审批范围内的补丁、命名验证配置、单机 SQLite 持久化执行与恢复，以及基于操作日志的有界审阅报告。

- Python 3.11+ 工程骨架、pytest / Ruff 配置。
- Provider-independent Message / ToolCall 与 LLMProvider Protocol。
- OpenAI Responses API 与 OpenAI-compatible Chat Completions Provider（同步与原生异步），支持 DashScope / Qwen 等兼容网关。
- FunctionTool / ToolRegistry、Single Agent Tool Calling Loop 和工具 allowlist。
- Agent Runtime 生命周期事件、Checkpoint / Resume、Tool Execution Ledger。
- SQLite Worker Lease、Persistent Run Queue、Dispatcher、有限重试与 DLQ。
- Native async durable execution：AsyncAgentWorker、AsyncRunDispatcher、queue/run lease heartbeat 与 fenced checkpoint persistence。
- Phase 6.1：Durable dispatcher metadata-only lifecycle events，复用现有事件/观测基础；支持 claim、dispatch、retry、dead-letter、lease-loss 和 graceful drain 事件，回调失败不影响任务执行。
- Phase 6.2：Queue summary counts、oldest pending/claimed age、SQLite transactional aggregate counters，以及复用 MetricsRecorder 的 queue / dispatcher 指标；不暴露任务正文或高基数标识。
- Phase 6.3：可选 OpenTelemetry dispatch attempt span，将 Dispatcher lifecycle events 与现有 Agent / model / tool spans 建立真实父子关联；不伪造 Trace ID，不增加高基数 metric labels。
- Phase 6.4：durable worker CLI 提供 queue-summary 聚合状态、per-run sanitized error type 和有上限的 dead-letter 检查；例行诊断不输出任务正文或原始异常消息。
- Phase 6.5：通过确定性 fault-injection 测试验证 event callback、MetricsRecorder 与 OpenTelemetry 记录异常不会改变 durable queue 执行结果或绕过 queue lease fencing；未知外部副作用结果仍进入人工 reconciliation。
- Context Management：上下文预算、工具调用原子组、历史摘要、Checkpoint 持久化和恢复。
- Provider-backed summarizer、内容不落日志的摘要指标和确定性摘要回归检查。
- Task Planning V1：Provider-independent 任务模型、依赖 DAG 校验、任务状态转换、ready/blocked 派生视图，以及 InMemory / SQLite 乐观锁持久化。
- Task Execution V1.3：注入式 TaskExecutor、自动 Heartbeat、统一 SQLite 执行存储、原子任务领取与租约获取、基于 fencing token 的原子结果提交，以及过期任务恢复。
- Evaluation System V1.2：确定性评估、版本化数据集与 SQLite 报告持久化，并提供可选 LLM-as-a-Judge 语义评分；模型评分是启发式信号，不替代事实核验或人工审核。
- Observability Trace Foundation V1：Provider-independent TraceSpan、父子 Span 关联、敏感属性键脱敏，以及 InMemory / SQLite TraceStore。
- Agent Trace Instrumentation V1：可选注入 TraceStore，自动记录 Agent 根 Span、模型调用 Span 和工具执行 Span；只采集运行元数据，Trace 写入失败不影响 Agent。
- Task / Worker Trace Correlation V1：TaskExecutionEngine 记录 task.execute Span，AgentWorker 记录 worker.resume Span；包含 worker ID、task ID、fencing token 和执行状态，不记录业务正文。
- Structured Logging Foundation V1：基于标准库 LogRecord 提供结构化字段、ContextVar 关联上下文、字段 allowlist 与敏感字段过滤；Agent、Task、Worker 生命周期输出统一事件字段，不配置全局 Handler。
- Metrics Foundation V1：提供 provider-neutral MetricPoint / MetricsRecorder、线程安全 InMemoryMetricsRecorder；Agent 事件、上下文 token 估算、Task 执行和 Worker resume 输出计数与耗时观测，默认限制低基数标签。
- Observability Security V1：限制 Trace 元数据长度、扩展敏感键脱敏，并为 InMemory / SQLite TraceStore 提供按 trace 和 cutoff 显式删除能力；保留期调度与外部日志/指标后端清理由宿主应用负责。
- Phase 8.6.1 Resource Budget Foundation：提供线程安全、进程内共享的模型请求数、输入/输出 Token 与 USD 成本预算；支持并发预留、实际用量结算、释放及超限快照。实际用量优先于估算值，超估部分会被如实记录。
- M6-E Persistent Tenant Budget：Agent Console 的真实模型模式使用宿主配置的持久化 tenant budget；所有 Agent 版本和 Workflow 步骤共享租户额度，Worker/Workflow task lease 与预算账本同库 fencing，提供用量/最近审计 UI、完整 SQLite 备份恢复。Standalone Console 每个数据目录固定一个租户；多租户服务由 Spring Host 提供。

> 当前 Runtime / Queue / Plan Store 仍以单机 SQLite 为主，不是生产级多主机分布式调度平台。

## 快速开始

~~~bash
python -m venv .venv
# Windows PowerShell
.venv\\Scripts\\Activate.ps1
# macOS / Linux
source .venv/bin/activate

python -m pip install -e ".[dev]"
python -m pytest
python -m ruff check .
~~~

复制仓库根目录的 .env.example 为 .env，填写网关、模型和 API Key。示例会通过 python-dotenv 自动加载该文件。真实 .env 已被 Git 忽略，不要提交或分享 API Key。

运行真实模型 + 本地工具调用示例：

~~~bash
python examples/openai_tool_calling.py
~~~

### 本地 MCP 工具

运行 `python -m pip install -e ".[mcp]"` 安装可选集成。由控制台操作者准备 JSON 配置，并在现有启动命令中增加 `--mcp-config <配置文件>`。以下示例注册本地 stdio 服务端的只读库存查询。

```json
{
  "command": "python",
  "args": ["inventory_server.py"],
  "timeout": 10,
  "tools": {
    "mcp_inventory": {
      "name": "lookup",
      "description": "Look up stock for a SKU.",
      "schema": {
        "type": "object",
        "properties": {"sku": {"type": "string", "maxLength": 12}},
        "required": ["sku"],
        "additionalProperties": false
      }
    }
  }
}
```

用于本地演示的 `inventory_server.py` 可以由安装同一可选依赖的 Python 运行。

```python
from mcp.server.fastmcp import FastMCP

inventory = FastMCP("Local inventory")

@inventory.tool()
def lookup(sku: str) -> dict:
    return {"sku": sku, "available": 7}

if __name__ == "__main__":
    inventory.run()
```

配置中的 `name` 对应服务端函数名 `lookup`。从启动目录解析相对路径，或在配置中填写绝对路径。配置加载后，在 Agent Console 注册或编辑 Agent 时显式选中 `mcp_inventory`。Workflow 运行同一已绑定的 Agent 版本时也可使用该工具。

每次调用在新的本地 stdio 会话中执行。只配置可信、适合重试的只读服务端。配置由宿主控制，工具描述和输入 Schema 也由宿主提供。控制台校验输入并限制请求与结果的大小，失败时返回简短错误。删除宿主工具配置后需重启控制台，并为仍引用该工具的 Agent 或 Workflow 选择更新的版本。

**安全边界：** stdio MCP 服务作为控制台子进程运行，拥有与控制台进程相同的操作系统用户权限；这不是进程沙箱或容器隔离。工具 allowlist、Schema、超时和数据大小限制约束的是 Agent 可调用的 MCP 接口，不会限制服务端进程对本机文件、网络或其他操作系统资源的访问。只加载经过操作者审查的命令、参数和服务端代码；不要把不可信 MCP 服务接入具有敏感文件或凭据访问权限的控制台。即使子进程环境变量被清空，也不能将其视为权限隔离。

### Create Coding Agent tasks from the Runs console

The local Runs console can optionally create durable Coding Agent tasks, show the
generated plan, collect explicit write-scope/validation approval, and track the
run in the unified history. This is a host-configured local-repository feature;
it is disabled unless all Coding Agent settings are supplied at startup.

Configure a clean trusted Git checkout with an `origin` remote, a stable
repository ID, exact writable repository-relative paths, and one host-owned
validation command. The task snapshot stores only a SHA-256 fingerprint of the
origin URL, not the URL itself. For example:

```powershell
python -m agent_engineering.agent_console `
  --data C:/aep-console/data `
  --port 8085 `
  --env-file C:/aep-console/model.env `
  --budget-config C:/aep-console/budget.json `
  --tenant-id local-tenant `
  --coding-repo C:/checkouts/my-project `
  --coding-repository-id company/my-project `
  --coding-write-path src/app.py `
  --coding-validation-executable python `
  --coding-validation-arg=-m `
  --coding-validation-arg=pytest `
  --coding-validation-arg=-q `
  --coding-trusted-local
```

Open `/runs` and submit a natural-language goal. Review the proposed tasks,
their dependencies and acceptance criteria, the writable paths, and the
validation profile before approving the run.

Submission captures the checkout identity, branch, base revision, write
allowlist, and validation configuration. Approval and the worker both check
this snapshot. The worker also requires a clean checkout before the first
edit. If the checkout or policy changes, submit a fresh task for review after
resolving the change. Pending runs created before policy snapshots were
introduced also need a fresh task. Existing runs remain visible after a console
restart.

Use **Cancel Coding Agent run** in Unified Runs to cancel an execution after
approval. Queued runs stop immediately. Active runs show `cancelling` until
the worker reaches an execution boundary. Provider and validation calls
already in progress can finish, and previously written changes remain on
disk for review. Use **Reject plan** to decline a plan before approval.

For host-reviewed, retry-safe validation commands, opt into automatic repair with
`--coding-validation-retry-safe`. Use `--coding-max-repair-attempts` to set a bound
of 0–2 (default 1). Configure these options before submitting and approving a
task. Pending runs created before the repair-policy fingerprint was introduced
must be submitted again; completed runs remain inspectable.

After an interruption, reopen the console with the same checkout,
configuration, and run database. The worker waits for its previous leases
to expire and reconciles journaled edits before continuing. An interrupted
validation whose outcome cannot be established may require manual review.
An interrupted automatic repair requires manual review of the retained workspace
and operation journal before another task can be submitted.

The host owns the repository path, writable-path allowlist, validation
executable/arguments, provider credentials, tenant budget binding, and database
location. Planner and patch-generation model calls are charged to the same
host-configured tenant budget as Agent and Workflow runs. Plan, approval, and
terminal execution spans are correlated to the Coding Agent run ID in the
existing trace store. The browser cannot supply or expand these settings. `--coding-trusted-local` is a required
operator opt-in: the configured validation command executes with the console
process's operating-system permissions; it is not a sandbox. Use only a trusted
checkout and a validation command you have reviewed. Keep the Coding Agent
database outside the target checkout. The local console remains bound to
loopback and requires its per-session console token for writes. This feature
does not commit, push, merge, or deploy generated changes.

### Optional Coding Agent history in the unified Runs console

The Runs console can optionally display durable Coding Agent runs from an
existing host-managed SQLite database. Configure both environment variables
before starting the console:

- `AEP_CODING_RUN_DATABASE`: path to the existing durable Coding Agent SQLite database.
- `AEP_CODING_REPOSITORY_ID`: exact repository identity to display.

This integration is read-only. It does not create or migrate the database, start
or control runs, or expose prompts, diffs, raw validation output or full report
contents. Without both settings (or when the database file is absent), Coding
Agent history remains disabled while Agent and Workflow history continue to
work normally. Keep the database local and restrict filesystem access to the
trusted host process.

## 目录结构

~~~text
agent-engineering-platform/
├── agent_python/src/agent_engineering/
│   ├── agent.py
│   ├── checkpoint.py
│   ├── coding_plan.py
│   ├── context.py
│   ├── dispatcher.py
│   ├── execution.py
│   ├── evaluation.py
│   ├── evaluation_store.py
│   ├── models.py
│   ├── provider.py
│   ├── queue.py
│   ├── runtime.py
│   ├── summarization.py
│   ├── summary_evaluation.py
│   ├── task_planning.py
│   ├── task_execution.py
│   ├── tools.py
│   └── worker.py
├── docs/
│   ├── decisions/
│   ├── phase-1/
│   └── phase-2/
├── examples/
├── tests/
├── pyproject.toml
└── README.md
~~~

## 文档

- [M3 · 在真实 Git 仓库运行 Coding Agent](docs/m3-coding-workflow.md)
- [M4 · 多角色交付审查与单 Agent 对照](docs/m4-release-review.md)
- [M5 · 注册 Agent 并从浏览器提交任务](docs/m5-agent-console.md)
- [M5.2 · 从浏览器组合并运行 Workflow](docs/m5-2-workflow.md)
- [M5.3 · GitHub 只读 Workspace Tools](docs/m5-3-github-workspace-tools.md)
- [M6 · 从已安装的候选包运行本地发布冒烟](docs/v1-release-smoke.md)
- [M6 · Spring 到 Python 的提交、结果与取消验收](docs/v1-spring-runtime-smoke.md)
- [Phase 10 · Coding Agent 运维检查与数据库备份恢复](docs/phase-10/coding-operations.md)
- [Phase 9 · Coding Agent 宿主接入](docs/phase-9/coding-host.md)
- [Phase 8.6.1 · Resource Budget Foundation](docs/phase-8/resource-budgets.md)
- [Phase 8.6.3 · Provider Token Usage](docs/phase-8/provider-token-usage.md)
- [Phase 8.6.4 · Model Pricing](docs/phase-8/model-pricing.md)
- [Phase 8.6.5 · Budget Governance](docs/phase-8/budget-governance.md)
- [Persistent Runtime Budget · Shared Durable Worker](docs/phase-8/persistent-budget-runtime.md)
- [Phase 8.7 · Durable Run Intervention](docs/phase-8/run-intervention.md)
- [Phase 9 · Spring Boot 宿主](docs/phase-9/spring-host.md)
- [Phase 10.1 · 验证命令隔离](docs/phase-10/validation-isolation.md)
- [Phase 10.2 · 通用工具命令隔离](docs/phase-10/isolated-tools.md)
- [Phase 10.3 · Spring 宿主租户权限与配额](docs/phase-10/tenant-governance.md)
- [Phase 10.4 · 沙箱容器崩溃回收](docs/phase-10/sandbox-recovery.md)
- [Phase 8.5.2 · Multi-Agent 调度 Trace](docs/phase-8/multi-agent-tracing.md)
- [Phase 8.4 · Multi-Agent JSON 宿主接口](docs/phase-8/multi-agent-host-json.md)
- [Phase 8 · Multi-Agent 协作基础](docs/phase-8/multi-agent-foundation.md)
- [Phase 7 · 离线验收与可运行示例](docs/phase-7/offline-acceptance.md)
- [Phase 7 · Coding Plan Generation and Approval](docs/phase-7/coding-plan.md)
- [Phase 7 · Repository Workspace](docs/phase-7/workspace.md)

- [Phase 6 · Queue Metrics and Bounded Inspection](docs/phase-6/queue-metrics.md)
- [Phase 6 · OpenTelemetry Dispatch Correlation](docs/phase-6/opentelemetry-correlation.md)
- [Phase 6 · Durable Execution Observability Architecture](docs/phase-6/architecture.md)
- [Phase 5 · Durable Async Execution](docs/phase-5/architecture.md)
- [ADR-0030：Durable Async Agent Execution（Proposed）](docs/decisions/ADR-0030-durable-async-execution.md)
- [Phase 4 · Agent Production Runtime](docs/phase-4/production-runtime.md)
- [ADR-0026：Production Runtime Evolution（Proposed）](docs/decisions/ADR-0026-production-runtime-evolution.md)
- [Phase 1 · Runtime Foundation](docs/phase-1/runtime-foundation.md)
- [Phase 1 · Reliability Hardening](docs/phase-1/v1.1-reliability-hardening.md)
- [ADR-0007：Context Management](docs/decisions/ADR-0007-context-management.md)
- [ADR-0008：Provider-backed Context Summarization and Evaluation](docs/decisions/ADR-0008-context-summarization-and-evaluation.md)
- [ADR-0009：Task Planning V1](docs/decisions/ADR-0009-task-planning-v1.md)
- [Context Management V1.3](docs/phase-2/context-management.md)
- [Task Planning V1](docs/phase-2/task-planning.md)
- [ADR-0010：Leased Task Execution](docs/decisions/ADR-0010-leased-task-execution.md)
- [ADR-0011：Automatic Task Lease Heartbeat](docs/decisions/ADR-0011-automatic-task-lease-heartbeat.md)
- [Evaluation System V1.1](docs/phase-2/evaluation-persistence.md)
- [ADR-0014：Versioned Evaluation Datasets and Reports](docs/decisions/ADR-0014-versioned-evaluation-datasets-and-reports.md)
- [Evaluation System V1](docs/phase-2/evaluation.md)
- [Evaluation System V1.2 · LLM-as-a-Judge](docs/phase-2/evaluation-llm-judge.md)
- [ADR-0015：LLM-as-a-Judge Evaluation](docs/decisions/ADR-0015-llm-as-a-judge-evaluation.md)
- [Observability · Trace Foundation V1](docs/phase-2/observability-tracing.md)
- [ADR-0016：Trace Model and Local Persistence](docs/decisions/ADR-0016-trace-model-and-local-persistence.md)
- [Observability · Agent Trace Instrumentation V1](docs/phase-2/observability-agent-tracing.md)
- [ADR-0017：Agent Lifecycle Trace Instrumentation](docs/decisions/ADR-0017-agent-lifecycle-trace-instrumentation.md)
- [ADR-0025：OpenTelemetry Integration Architecture](docs/decisions/ADR-0025-opentelemetry-integration-architecture.md)
- [OpenTelemetry Agent Trace Integration](docs/phase-3/opentelemetry-agent-tracing.md)
- [OpenTelemetry Task Tracing and Metrics](docs/phase-3/opentelemetry-task-and-metrics.md)
- [OpenTelemetry Collector End-to-End](docs/phase-3/opentelemetry-collector.md)
- [Observability · Task and Worker Trace Correlation V1](docs/phase-2/observability-task-worker-tracing.md)
- [ADR-0018：Task and Worker Trace Correlation](docs/decisions/ADR-0018-task-worker-trace-correlation.md)
- [Observability · Structured Logging Foundation V1](docs/phase-2/observability-structured-logging.md)
- [ADR-0019：Structured Logging Foundation](docs/decisions/ADR-0019-structured-logging-foundation.md)
- [Observability · Metrics Foundation V1](docs/phase-2/observability-metrics.md)
- [ADR-0020：Metrics Foundation](docs/decisions/ADR-0020-metrics-foundation.md)
- [ADR-0021：Observability Data Minimization and Trace Retention](docs/decisions/ADR-0021-observability-data-minimization-and-retention.md)

## Context Management（Phase 2）

Agent 支持可选的 `ContextManager`，按预算构建发送给 Provider 的上下文视图；系统指令固定保留，工具调用与对应工具结果作为整体保留。可选注入 `ContextSummarizer`，在历史超预算时压缩较早的完整对话组，并把摘要及覆盖边界持久化到 Checkpoint；原始完整 transcript 始终保留，恢复时从已保存摘要继续增量压缩。

V1.3 增加 `ProviderContextSummarizer`，复用 `LLMProvider` 接口调用模型生成摘要，并提供提示注入防护提示、禁用工具调用、失败显式传播，以及不含正文的延迟/token 估算指标。另提供确定性摘要回归评估，可检查关键事实标记和已知危险指令泄漏。该评估是词面检查，不等同于语义质量评估。默认 Token Counter 是近似估算，生产使用应注入目标模型对应的 Tokenizer。详见 [Context Management V1.3](docs/phase-2/context-management.md)。

## Task Planning（Phase 2）

Task Planning V1 将用户目标转成带依赖关系的任务 DAG。Provider 只负责提出结构化计划，平台负责严格校验依赖、循环和字段；所有任务从 PENDING 开始，必须按依赖顺序转换状态。支持 ready / blocked 任务派生视图，以及 InMemory / SQLite 持久化和乐观版本校验。

Task Execution V1.3 增加统一 SQLiteTaskExecutionStore：同一数据库事务内完成任务领取 + Lease 获取，以及 Lease 所有权校验 + 任务结果提交 + Lease 释放，消除统一存储模式下的 Plan Store / Lease Store check-then-write 竞态。自动 Heartbeat 仍负责同步执行期间续租。分离的 TaskPlanStore + TaskLeaseStore 仍兼容，但保留旧竞态。外部副作用与本地数据库无法跨系统原子提交；进程在外部动作后、本地提交前崩溃仍可能重放，因此依然是 at-least-once，必须使用稳定幂等键或下游对账。详见 [Task Planning V1](docs/phase-2/task-planning.md) 和 ADR-0012。

## 安全说明

不要将 API Key、访问令牌、真实业务数据或个人敏感信息提交到仓库。使用环境变量或本地未跟踪的环境文件。Agent Runtime 生命周期事件默认只包含 run_id、事件类型、轮次、工具名、耗时、错误类型及必要的上下文计数指标，不包含原始工具参数、工具结果、消息正文或用户输入。摘要和规划均由模型生成，属于不可信数据；摘要和计划中的文本不得作为授权或工具执行依据。工具 allowlist 是工具名称级别的基础防线，不能替代参数级授权、人工审批或执行沙箱。当前工具仍在同一 Python 进程内同步执行，尚不具备强制超时和沙箱隔离能力。


## Evaluation System（Phase 2）

Evaluation System 提供确定性 Agent 回归评估：通过 EvaluationCase 定义输入和验收条件，通过可扩展 Evaluator 执行精确输出、必需/禁止短语和运行预算检查，再由 EvaluationSuite 汇总每个 case 的结果与通过率。V1.1 增加版本化 EvaluationDataset、SQLite 数据集版本存储、评估报告持久化，以及按数据集和版本回溯历史运行。评估器与 Agent/provider 解耦，可直接传入 Agent.run_with_result，也可使用 mock runner。V1.2 增加可选 LLMJudgeEvaluator，与确定性检查并列执行，严格校验 JSON 评分结果并将模型评分作为启发式信号；评估器失败按 case 隔离，不影响后续用例。详见 [Evaluation System V1](docs/phase-2/evaluation.md)、[V1.1 持久化](docs/phase-2/evaluation-persistence.md) 和 [V1.2 LLM-as-a-Judge](docs/phase-2/evaluation-llm-judge.md)。


## Observability Correlation

See [Observability Correlation Context V1](docs/phase-2/observability-correlation.md) for shared log context, explicit thread-pool propagation, trace ID namespaces, and low-cardinality metrics guidance.


## Observability Demo

Run the offline [end-to-end observability demo](examples/observability_end_to_end.py) to see correlated structured logs, Agent/Task traces, and low-cardinality metrics. See [the walkthrough](docs/phase-2/observability-demo.md) for setup and limitations.



## Durable Async Worker（Phase 5）

Submit durable Agent runs, start a worker, and inspect queue/checkpoint state with the [durable async worker example](examples/durable_async_worker.py):

~~~powershell
python -m pip install -e ".[async-openai]"
python examples/durable_async_worker.py submit "What is 23 multiplied by 19?" --run-id demo-001
python examples/durable_async_worker.py worker --owner-id worker-a
python examples/durable_async_worker.py queue-summary
python examples/durable_async_worker.py status demo-001
python examples/durable_async_worker.py dead-letters --limit 20
~~~

See [Durable Async Operations](docs/phase-5/operations.md) for restart recovery, competing workers, graceful drain, dead-letter inspection, and SQLite operational boundaries.

## Phase 8.6 · Resource Budgets

`AsyncAgent` can share a process-local `ResourceBudget` across Agent instances.
Each provider call reserves one request unit before dispatch and settles it on
success, failure, or cancellation. Budget exhaustion blocks the next provider
call before it is sent. AsyncAgent settles input and output counts from
normalized provider usage and tracks requests with unknown counts. See
[Resource Budget Foundation](docs/phase-8/resource-budgets.md) and
[Provider Token Usage](docs/phase-8/provider-token-usage.md).

## Native Async Runtime（Phase 4）

Phase 4 provides native async Agent execution, process-local admission limits,
and graceful runtime draining. The end-to-end integration example is
[async_runtime_end_to_end.py](examples/async_runtime_end_to_end.py); operational
startup, admission, shutdown, and recovery guidance is in
[Async Runtime Operations](docs/phase-4/runtime-operations.md). See the [Phase 4 acceptance report](docs/phase-4/acceptance.md) for the milestone evidence and operational boundaries.
