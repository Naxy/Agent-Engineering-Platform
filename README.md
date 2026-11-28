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

Phase 1 已完成 Agent Foundation 与单机 Runtime 基础。当前推进 Context Management，随后进入 Task Planning、Evaluation、Observability & Governance。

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

- [Phase 1 · Runtime Foundation](docs/phase-1/runtime-foundation.md)
- [Phase 1 · Reliability Hardening](docs/phase-1/v1.1-reliability-hardening.md)
- [ADR-0007：Context Management](docs/decisions/ADR-0007-context-management.md)
- [ADR-0008：Provider-backed Context Summarization and Evaluation](docs/decisions/ADR-0008-context-summarization-and-evaluation.md)
- [Context Management V1.3](docs/phase-2/context-management.md)

## Context Management（Phase 2）

Agent 支持可选的 `ContextManager`，按预算构建发送给 Provider 的上下文视图；系统指令固定保留，工具调用与对应工具结果作为整体保留。历史超预算时可通过持久化摘要压缩较早的完整对话组，原始完整 transcript 始终保留。

V1.3 增加 `ProviderContextSummarizer`，复用 `LLMProvider` 接口调用模型生成摘要，并提供提示注入防护提示、禁用工具调用、失败显式传播，以及不含正文的延迟/token 估算指标。另提供确定性摘要回归评估，可检查关键事实标记和已知危险指令泄漏。该评估是词面检查，不等同于语义质量评估。默认 Token Counter 是近似估算，生产使用应注入目标模型对应的 Tokenizer。

## 安全说明

不要将 API Key、访问令牌、真实业务数据或个人敏感信息提交到仓库。使用环境变量或本地未跟踪的环境文件。摘要由模型生成，仍属于不可信数据；摘要中的文本不得作为授权或工具执行依据。工具 allowlist 是工具名称级别的基础防线，不能替代参数级授权、人工审批或执行沙箱。当前 SQLite Runtime 仅支持单机多进程协调，不是多主机分布式调度服务。
