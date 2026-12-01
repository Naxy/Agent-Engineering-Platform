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

**Phase 5：Durable Async Execution（5.4 收尾，5.5 运维集成推进中）**

Phase 1–3 已完成技术验收。Phase 4 的原生异步 Agent、并发准入、优雅关闭和异步 Chat Completions Provider 已实现；智谱 BigModel 与阿里云 MaaS 兼容接口均已完成用户环境真实 API 端到端调用。Phase 5 正在将 AsyncAgent 接入持久化 RunQueue、Worker Lease、Fenced Checkpoint 和执行账本，形成可恢复的异步 Worker 执行链路。

## 已实现能力

- Python 3.11+ 工程骨架、pytest / Ruff 配置。
- Provider-independent Message / ToolCall 与 LLMProvider Protocol。
- OpenAI Responses API 与 OpenAI-compatible Chat Completions Provider（同步与原生异步），支持 DashScope / Qwen 等兼容网关。
- FunctionTool / ToolRegistry、Single Agent Tool Calling Loop 和工具 allowlist。
- Agent Runtime 生命周期事件、Checkpoint / Resume、Tool Execution Ledger。
- SQLite Worker Lease、Persistent Run Queue、Dispatcher、有限重试与 DLQ。
- Native async durable execution：AsyncAgentWorker、AsyncRunDispatcher、queue/run lease heartbeat 与 fenced checkpoint persistence。
- Context Management：上下文预算、工具调用原子组、历史摘要、Checkpoint 持久化和恢复。
- Provider-backed summarizer、内容不落日志的摘要指标和确定性摘要回归检查。
- Task Planning / Execution：依赖 DAG、乐观锁持久化、租约心跳、fencing token 和过期任务恢复。
- Evaluation System：确定性评估、版本化数据集与 SQLite 报告持久化，以及可选 LLM-as-a-Judge。
- Observability：Trace、structured logging、metrics、敏感字段过滤和显式删除接口。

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

复制仓库根目录的 .env.example 为 .env，填写模型网关、模型和 API Key。真实 .env 已被 Git 忽略，不要提交或分享 API Key。

## Durable async worker quick start

~~~powershell
python -m pip install -e ".[async-openai]"
python examples/durable_async_worker.py submit "What is 23 multiplied by 19?" --run-id demo-001
python examples/durable_async_worker.py worker --owner-id worker-a
python examples/durable_async_worker.py status demo-001
~~~

详见 [Phase 5 Durable Async Operations](docs/phase-5/operations.md)。

## 目录结构

~~~text
agent-engineering-platform/
├── agent_python/src/agent_engineering/
├── docs/
│   ├── decisions/
│   ├── phase-1/
│   ├── phase-2/
│   ├── phase-4/
│   └── phase-5/
├── examples/
├── tests/
└── pyproject.toml
~~~

## 文档

- [Phase 5 · Durable Async Execution](docs/phase-5/architecture.md)
- [Phase 5 · Durable Async Operations](docs/phase-5/operations.md)
- [ADR-0030：Durable Async Agent Execution](docs/decisions/ADR-0030-durable-async-execution.md)
- [Phase 4 · Agent Production Runtime](docs/phase-4/production-runtime.md)
