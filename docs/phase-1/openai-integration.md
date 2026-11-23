# OpenAI API 本地接入

本项目的 OpenAI 主接入使用 **Responses API**。现有 Agent Runtime 通过 `LLMProvider` Protocol 与模型 API 解耦；`OpenAIResponsesClient` 负责将内部 Message / ToolCall 转换为 Responses API 的 input items 和 function tools。

## 1. 前置条件

- Python 3.11+
- 一个可用的 OpenAI API Key
- 一个已开通 API 权限且支持 Responses API 与 function calling 的模型

注意：ChatGPT 订阅与 OpenAI API 计费是独立的。API 调用会按 API 账户的用量和价格计费。

## 2. 配置凭据

不要把 API Key 写入代码、提交到 Git 或粘贴到聊天中。仓库根目录提供了 `.env.example` 模板；复制为 `.env`，再填写网关、模型和 Key。真实的 `.env` 已被 `.gitignore` 排除，不会进入 Git 提交。

```dotenv
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=your-model-name
OPENAI_API_KEY=your-api-key
```

程序示例通过 `python-dotenv` 自动加载仓库根目录的 `.env`。安装依赖后可直接运行，无需手动 export。

Windows PowerShell（仅当前终端窗口有效；不使用 `.env` 时才需要）：

```powershell
$env:OPENAI_API_KEY = "your-api-key"
$env:OPENAI_MODEL = "your-model-name"
```

macOS / Linux（不使用 `.env` 时）：

```bash
export OPENAI_API_KEY="your-api-key"
export OPENAI_MODEL="your-model-name"
```

可选配置：

- `OPENAI_BASE_URL`：默认 `https://api.openai.com/v1`
- `OPENAI_MODEL`：模型名称；也可使用通用变量 `LLM_MODEL`
- `OPENAI_API_KEY`：优先读取；也兼容 `LLM_API_KEY`

## 3. 安装和运行

在仓库根目录执行：

```bash
python -m venv .venv
```

Windows PowerShell：

```powershell
.venv\\Scripts\\Activate.ps1
```

macOS / Linux：

```bash
source .venv/bin/activate
```

安装项目与开发依赖：

```bash
python -m pip install -e ".[dev]"
```

运行真实模型 + 本地工具调用示例：

```bash
python examples/openai_tool_calling.py
```

示例会请求模型调用本地 `multiply` 函数，再将工具结果发回模型生成最终回答。工具函数只在本地 Python 进程执行；模型只提出调用请求，Agent Runtime 决定是否执行。

## 4. 测试

不需要 API Key，也不会产生 API 费用：

```bash
python -m pytest
python -m ruff check .
```

Provider 测试使用 Mock HTTP 响应验证请求路径、Bearer 认证头、工具 Schema 转换、工具调用往返序列化和异常响应处理。它们不是对真实 OpenAI 服务的在线集成测试。

## 5. API 交互结构

Responses API 的工具调用流程：

1. Agent 将 system / user 消息和 function tool schema 交给 Provider。
2. Provider 请求 `POST /v1/responses`。
3. 模型返回 `function_call` output item。
4. Agent 在本地 ToolRegistry 中校验参数并执行对应函数。
5. Provider 将 `function_call` 和 `function_call_output` 作为后续 input items 发回模型。
6. 模型返回最终文本，Agent 将其交给调用方。

当前客户端设置 `store: false`，不使用服务端持久化会话；对话状态由本地 Agent Loop 管理。

## 6. 当前限制

- 当前实现为同步 HTTP 请求，不包含流式输出、自动重试、指数退避、速率限制处理和 Token 用量统计。
- 尚未进行真实 API 在线联调；Mock Provider 测试不能替代真实账号、模型权限和网络环境验证。
- Runtime 目前是教学用最小实现，工具执行尚无沙箱、权限审批、超时隔离或持久化恢复能力。
- 对于包含 reasoning 与 function call 的模型响应，Provider 会在同一进程内缓存并在下一轮工具调用时原样带回 Responses API output items；该缓存不具备跨进程持久化能力。
