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

## 当前阶段

**Phase 2：Agent Engineering**

Phase 1 已完成 Agent Foundation 与单机 Runtime 基础。Phase 2 按 Context Management、Task Planning、Evaluation、Observability & Governance 逐步推进。

## 已实现能力

- Python 3.11+ 工程骨架、pytest / Ruff 配置。
- Provider-independent Message / ToolCall 与 LLMProvider Protocol。
- OpenAI Responses API 与 OpenAI-compatible Chat Completions Provider。
- FunctionTool / ToolRegistry、Single Agent Tool Calling Loop 和工具 allowlist。
- Agent Runtime 生命周期事件、Checkpoint / Resume、Tool Execution Ledger。
- SQLite Worker Lease、Persistent Run Queue、Dispatcher、有限重试与 DLQ。
- Context Management：上下文预算、工具调用原子组、历史摘要、Checkpoint 持久化和恢复。
- Provider-backed summarizer、内容不落日志的摘要指标和确定性摘要回归检查。
- Task Planning V1：Provider-independent 任务模型、依赖 DAG 校验、任务状态转换、ready/blocked 派生视图，以及 InMemory / SQLite 乐观锁持久化。
- Task Execution V1.2：注入式 TaskExecutor、基于租约的任务领取、并发 worker 协调、fencing token、过期任务恢复、自动 Heartbeat 和执行结果持久化。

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

## 目录结构

~~~text
agent-engineering-platform/
├── agent_python/src/agent_engineering/
│   ├── agent.py
│   ├── checkpoint.py
│   ├── context.py
│   ├── dispatcher.py
│   ├── execution.py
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

- [Phase 1 · Runtime Foundation](docs/phase-1/runtime-foundation.md)
- [Phase 1 · Reliability Hardening](docs/phase-1/v1.1-reliability-hardening.md)
- [ADR-0007：Context Management](docs/decisions/ADR-0007-context-management.md)
- [ADR-0008：Provider-backed Context Summarization and Evaluation](docs/decisions/ADR-0008-context-summarization-and-evaluation.md)
- [ADR-0009：Task Planning V1](docs/decisions/ADR-0009-task-planning-v1.md)
- [Context Management V1.3](docs/phase-2/context-management.md)
- [Task Planning V1](docs/phase-2/task-planning.md)
- [ADR-0010：Leased Task Execution](docs/decisions/ADR-0010-leased-task-execution.md)
- [ADR-0011：Automatic Task Lease Heartbeat](docs/decisions/ADR-0011-automatic-task-lease-heartbeat.md)

## Context Management（Phase 2）

Agent 支持可选的 `ContextManager`，按预算构建发送给 Provider 的上下文视图；系统指令固定保留，工具调用与对应工具结果作为整体保留。可选注入 `ContextSummarizer`，在历史超预算时压缩较早的完整对话组，并把摘要及覆盖边界持久化到 Checkpoint；原始完整 transcript 始终保留，恢复时从已保存摘要继续增量压缩。

V1.3 增加 `ProviderContextSummarizer`，复用 `LLMProvider` 接口调用模型生成摘要，并提供提示注入防护提示、禁用工具调用、失败显式传播，以及不含正文的延迟/token 估算指标。另提供确定性摘要回归评估，可检查关键事实标记和已知危险指令泄漏。该评估是词面检查，不等同于语义质量评估。默认 Token Counter 是近似估算，生产使用应注入目标模型对应的 Tokenizer。详见 [Context Management V1.3](docs/phase-2/context-management.md)。

## Task Planning（Phase 2）

Task Planning V1 将用户目标转成带依赖关系的任务 DAG。Provider 只负责提出结构化计划，平台负责严格校验依赖、循环和字段；所有任务从 PENDING 开始，必须按依赖顺序转换状态。支持 ready / blocked 任务派生视图，以及 InMemory / SQLite 持久化和乐观版本校验。

Task Execution V1.2 增加独立执行引擎：通过 TaskExecutor 注入实际工作逻辑，基于 Task Lease 领取 Ready Tasks，支持多个 Worker 并行领取独立任务、过期租约接管、fencing token、后台自动续租和结果持久化。同步执行器运行期间由独立线程续租；租约丢失后不提交该 Worker 的结果，但不会强制终止同步函数。失败任务仍为终态，不自动重试。执行引擎不会把计划当作授权；外部副作用必须由执行器提供幂等保障。详见 [Task Planning V1](docs/phase-2/task-planning.md) 和 ADR-0010。

## 安全说明

不要将 API Key、访问令牌、真实业务数据或个人敏感信息提交到仓库。使用环境变量或本地未跟踪的环境文件。Agent Runtime 生命周期事件默认只包含 run_id、事件类型、轮次、工具名、耗时、错误类型及必要的上下文计数指标，不包含原始工具参数、工具结果、消息正文或用户输入。摘要和规划均由模型生成，属于不可信数据；摘要和计划中的文本不得作为授权或工具执行依据。工具 allowlist 是工具名称级别的基础防线，不能替代参数级授权、人工审批或执行沙箱。当前工具仍在同一 Python 进程内同步执行，尚不具备强制超时和沙箱隔离能力。
