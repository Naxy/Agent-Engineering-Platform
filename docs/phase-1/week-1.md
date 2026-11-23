# Phase 1 · Week 1：LLM Client 与 Tool Calling

## 本周目标

建立可运行的 Python Agent 基础工程，理解并实现模型交互、统一消息结构和最小工具调用闭环。

## 已实现范围

- Message / ToolCall：与 Provider 解耦的消息模型。
- LLMProvider：可替换的模型提供方协议。
- OpenAICompatibleChatClient：基于 Python 标准库的 Chat Completions HTTP 客户端。
- FunctionTool / ToolRegistry：工具定义、Schema 导出、参数基础校验和执行。
- Agent：有最大轮数限制的单 Agent 工具调用循环。
- Fake Provider 测试：不需要真实 API Key 即可验证 Agent 行为。

## 环境准备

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

## 配置真实模型

通过环境变量配置，不要把密钥写入代码或提交到 Git：

```powershell
$env:LLM_API_KEY = "your-api-key"
$env:LLM_BASE_URL = "https://api.openai.com/v1"
$env:LLM_MODEL = "your-model-name"
```

```bash
export LLM_API_KEY="your-api-key"
export LLM_BASE_URL="https://api.openai.com/v1"
export LLM_MODEL="your-model-name"
```

客户端请求 /chat/completions。不同厂商的 OpenAI-compatible API 在工具调用字段、错误响应和模型能力上可能存在差异；接入具体服务时需要增加契约测试，不应假设完全兼容。

## 当前边界

- 本周实现的是基础 Agent Loop，不是生产级 Runtime。
- Schema 校验覆盖常用 JSON 类型与 required / additionalProperties，不等同完整 JSON Schema 校验。
- 工具执行目前是同步进程内调用，没有沙箱、并发隔离或人工审批。
- HTTP 客户端暂未实现流式响应、重试、熔断和 Token 用量统计。
- 真实 Provider 集成测试需要单独配置凭据，默认测试不访问外网。

## 验收标准

1. 无 API Key 时，单元测试可完整验证 Tool Calling 闭环。
2. Agent 能根据模型 ToolCall 找到工具并执行。
3. 工具参数缺失、类型不匹配、未知工具会被拒绝。
4. Agent 有最大轮数限制，不会无限循环。
5. 真实模型凭据仅通过环境变量提供。
