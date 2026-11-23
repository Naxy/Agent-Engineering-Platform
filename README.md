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
- 工具调用请求、参数、执行结果和耗时通过 Python logging 输出。
- Fake Provider 自动化测试，无需 API Key 即可验证核心流程。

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
│   ├── models.py
│   ├── provider.py
│   └── tools.py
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
- [模型网关接入与本地联调](docs/phase-1/openai-integration.md)
- [ADR-0001：Python Agent 原型技术决策](docs/decisions/ADR-0001-python-agent-prototype.md)

## 安全说明

不要将 API Key、访问令牌、真实业务数据或个人敏感信息提交到仓库。使用环境变量或本地未跟踪的环境文件。当前示例日志会输出工具参数和结果，仅适用于无敏感数据的本地演示；生产环境必须按数据分级脱敏或关闭相关日志。
