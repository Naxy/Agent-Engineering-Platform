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
- Provider-independent Message / ToolCall 数据模型。
- LLMProvider Protocol、OpenAI Responses API Client（主接入）与 OpenAI-compatible Chat Completions Client（兼容接入）。
- FunctionTool / ToolRegistry：工具 Schema、基础参数校验与执行。
- 有最大轮数限制的 Single Agent Tool Calling Loop。
- Fake Provider 自动化测试，无需 API Key 即可验证核心流程。

## 快速开始

```bash
python -m venv .venv
# Windows PowerShell
.venv\\Scripts\\Activate.ps1
# macOS / Linux
source .venv/bin/activate

python -m pip install -e ".[dev]"
python -m pytest
python -m ruff check .
```

配置 OpenAI Responses API 时使用环境变量，不要将密钥提交到仓库：

```powershell
$env:OPENAI_API_KEY = "your-api-key"
$env:OPENAI_MODEL = "your-model-name"
```

```bash
export OPENAI_API_KEY="your-api-key"
export OPENAI_MODEL="your-model-name"
```

默认 OpenAI 接入使用 Responses API（`/responses`）；原有 Chat Completions 客户端仍保留，用于兼容其他 OpenAI-style 服务。详见 [OpenAI API 本地接入](docs/phase-1/openai-integration.md)。

## 目录结构

```text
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
```

## 文档

- [Phase 1 · Week 1 实施说明](docs/phase-1/week-1.md)
- [OpenAI API 本地接入](docs/phase-1/openai-integration.md)
- [ADR-0001：Python Agent 原型技术决策](docs/decisions/ADR-0001-python-agent-prototype.md)

## 安全说明

不要将 API Key、访问令牌、真实业务数据或个人敏感信息提交到仓库。使用环境变量或本地未跟踪的环境文件。
