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

**Phase 1 / M1：LLM Engineering + Agent 基础原理**

当前实现：

- Python 3.11+ 工程骨架、pytest / Ruff 配置。
- Provider-independent Message / ToolCall 数据模型与 LLMProvider Protocol。
- OpenAIResponsesClient（Responses API）和 OpenAICompatibleChatClient（Chat Completions）两种 Provider。
- 当前真实模型示例使用 OpenAI-compatible Chat Completions，支持 LLM_* 和 OPENAI_* 环境变量。
- FunctionTool / ToolRegistry：工具 Schema、基础参数校验与本地执行。
- 有最大轮数限制的 Single Agent Tool Calling Loop。
- Agent Runtime 基础：run_id、运行结果模型、生命周期事件和结构化事件回调。
- 显式 `allowed_tools` allowlist 同时限制模型可见的工具 Schema 和本地工具执行。
- Checkpoint：不可变 AgentRunState、CheckpointStore Protocol、InMemoryCheckpointStore 和 SQLiteCheckpointStore；Agent 可在模型响应、工具结果、完成/失败边界自动保存状态。
- Checkpoint 写入使用乐观版本校验，检测并拒绝 stale writes。
- 事件默认不携带原始工具参数或结果，降低可观测性数据泄露风险。
- Fake Provider 与完整自动化测试，无需 API Key 即可验证核心流程。
- Agent Resume：恢复 RUNNING checkpoint 和 Provider continuation state。
- Tool Execution Ledger：持久化工具执行状态与稳定幂等键，避免对已成功工具调用进行本地重复执行。
- Worker Lease：提供 SQLite 单机多进程范围的运行租约和 heartbeat。
- Persistent Run Queue / Dispatcher：持久化任务提交、原子领取、租约续期、恢复、有限重试和 Dead Letter Queue。

> 当前实现是可运行的 Agent Foundation 与单机 Runtime 原型，不是生产级分布式调度平台。SQLite 不提供多主机协调能力。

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

当前示例通过 OpenAICompatibleChatClient 请求 /chat/completions。如果你的网关支持 Responses API，也可以直接使用 OpenAIResponsesClient；两种 Provider 均实现相同的 LLMProvider Protocol。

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
│   ├── tools.py
│   └── worker.py
├── docs/
│   ├── decisions/
│   └── phase-1/
├── examples/
├── tests/
├── pyproject.toml
└── README.md
~~~

## 文档

- [Phase 1 · Week 1 实施说明](docs/phase-1/week-1.md)
- [Agent Runtime Foundation](docs/phase-1/runtime-foundation.md)
- [ADR-0005：Persistent Run Queue and Dispatcher](docs/decisions/ADR-0005-persistent-run-queue-and-dispatcher.md)
- [模型网关接入与本地联调](docs/phase-1/openai-integration.md)
- [ADR-0001：Python Agent 原型技术决策](docs/decisions/ADR-0001-python-agent-prototype.md)
- [ADR-0002：Agent Run State 与 Checkpoint](docs/decisions/ADR-0002-agent-run-checkpoints.md)
- [ADR-0003：Tool Execution Reliability](docs/decisions/ADR-0003-tool-execution-reliability.md)
- [ADR-0004：Worker Lease 与协作式所有权](docs/decisions/ADR-0004-worker-lease-and-cooperative-ownership.md)
- [ADR-0007：Context Management](docs/decisions/ADR-0007-context-management.md)
- [ADR-0008：Provider-backed Context Summarization and Evaluation](docs/decisions/ADR-0008-context-summarization-and-evaluation.md)

## Context Management（Phase 2）

Agent 支持可选的 `ContextManager`，按预算构建发送给 Provider 的上下文视图；系统指令固定保留，工具调用与对应工具结果作为整体保留。可选注入 `ContextSummarizer`，在历史超预算时压缩较早的完整对话组，并把摘要及覆盖边界持久化到 Checkpoint；原始完整 transcript 始终保留，恢复时从已保存摘要继续增量压缩。

V1.3 增加 `ProviderContextSummarizer`，复用 `LLMProvider` 接口调用模型生成摘要，并提供提示注入防护提示、禁用工具调用、失败显式传播，以及不含正文的延迟/token 估算指标。另提供确定性摘要回归评估，可检查关键事实标记和已知危险指令泄漏。该评估是词面检查，不等同于语义质量评估。默认 Token Counter 是近似估算，生产使用应注入目标模型对应的 Tokenizer。详见 [Context Management V1.3](docs/phase-2/context-management.md)。

## 安全说明

不要将 API Key、访问令牌、真实业务数据或个人敏感信息提交到仓库。使用环境变量或本地未跟踪的环境文件。Agent Runtime 生命周期事件默认只包含 run_id、事件类型、轮次、工具名、耗时、错误类型及必要的上下文计数指标，不包含原始工具参数、工具结果、消息正文或用户输入。事件接收器应避免记录敏感上下文。摘要由模型生成，仍属于不可信数据；摘要中的文本不得作为授权或工具执行依据。工具 allowlist 是工具名称级别的基础防线，不能替代参数级授权、人工审批或执行沙箱。当前工具仍在同一 Python 进程内同步执行，尚不具备强制超时和沙箱隔离能力。

### Runtime reliability

The Agent runtime includes resumable checkpoints, a durable tool execution ledger, cooperative Worker leases, and a persistent Run Queue / Dispatcher. Configure `SQLiteExecutionLedger`, `SQLiteCheckpointStore`, `SQLiteWorkerLeaseStore`, and `SQLiteRunQueue` with the same local database path for single-host, multi-process coordination. Use `AgentWorker.resume(run_id)` to acquire and heartbeat a run lease. Side-effecting tools should consume the supplied idempotency key through `FunctionTool.context_handler`.

The queue persists raw `user_input`; define encryption, access control, retention, and deletion policies before storing sensitive business data. SQLite Worker leases and the queue are not multi-host coordination services. The fencing token is exposed but not yet enforced by all downstream stores, and in-flight synchronous calls cannot be forcibly cancelled after lease loss. See [Runtime Foundation](docs/phase-1/runtime-foundation.md) and [ADR-0004](docs/decisions/ADR-0004-worker-lease-and-cooperative-ownership.md) for the precise guarantees and limits.
