# 模型网关接入与本地联调

本项目通过 LLMProvider Protocol 隔离模型服务协议，当前提供两种实现：

- OpenAICompatibleChatClient：请求 /chat/completions，用于支持 OpenAI-compatible Chat Completions 的模型网关。当前真实联调示例使用此客户端。
- OpenAIResponsesClient：请求 /responses，用于支持 OpenAI Responses API 的服务。

两者共用 Agent、Message、ToolCall、FunctionTool 和 ToolRegistry，不需要因模型协议变化修改 Agent 核心逻辑。

## 1. 前置条件

- Python 3.11+
- 可访问的模型网关和有效 API Key
- 已开通权限、支持 Function Calling 的模型
- 对应网关支持的 API 协议（Chat Completions 或 Responses API）

注意：ChatGPT 订阅与 OpenAI API 计费相互独立。通过 API 网关调用模型可能产生相应费用，具体以服务提供方计费规则为准。

## 2. 配置凭据

不要把 API Key 写入代码、提交到 Git 或粘贴到聊天中。复制仓库根目录的 .env.example 为 .env，填写网关、模型和 Key：

~~~dotenv
OPENAI_BASE_URL=https://your-gateway.example.com/v1
OPENAI_MODEL=your-model-name
OPENAI_API_KEY=your-api-key
~~~

OPENAI_* 是当前示例默认读取的配置名；兼容客户端也支持通用 LLM_* 配置。两组变量同时存在时，LLM_* 优先：

| 配置 | Chat Completions 客户端读取顺序 |
|---|---|
| API Key | 构造参数 → LLM_API_KEY → OPENAI_API_KEY |
| Base URL | 构造参数 → LLM_BASE_URL → OPENAI_BASE_URL → 默认地址 |
| Model | 构造参数 → LLM_MODEL → OPENAI_MODEL |

OPENAI_BASE_URL 应填写 API 根路径，不要附加 /chat/completions 或 /responses。例如网关文档给出的完整请求路径是 https://gateway.example.com/v1/chat/completions，则 Base URL 应填写 https://gateway.example.com/v1。

真实的 .env 已被 .gitignore 排除。示例通过 python-dotenv 自动加载仓库根目录的 .env；直接在其他程序中实例化 Provider 时，需要由调用方自行加载环境变量或在构造函数中传入配置。

## 3. 安装和运行

在仓库根目录执行：

~~~bash
python -m venv .venv
python -m pip install -e ".[dev]"
python -m pytest
python -m ruff check .
python examples/openai_tool_calling.py
~~~

Windows PowerShell 激活虚拟环境：

~~~powershell
.venv\\Scripts\\Activate.ps1
~~~

macOS / Linux 激活虚拟环境：

~~~bash
source .venv/bin/activate
~~~

当前示例注册了本地 multiply(left, right) 工具，并要求模型通过 Function Calling 请求执行乘法。当前日志记录工具名称、耗时和错误类型，不默认打印原始参数或执行结果。真实模型调用和工具执行闭环已在 2026-11-23 完成一次端到端验证，历史验收日志见下文。

## 4. 工具调用闭环

一次成功的工具调用应包含以下步骤：

1. Agent 将 system / user 消息和已注册工具的 Schema 交给 Provider。
2. Provider 将请求转换为对应协议并调用模型网关。
3. 模型返回 ToolCall（例如 multiply，参数为 left=23, right=19）。
4. Agent 在本地 ToolRegistry 中查找工具，校验参数与授权策略并执行 Python 函数。
5. Agent 将工具执行结果作为 tool output 发回 Provider。
6. 模型读取工具结果并生成最终回答。

仅看到模型回答 23 × 19 = 437 不能单独证明发生过本地工具调用；应结合模型 ToolCall 和本地工具执行的日志或事件验证。

### 工具 allowlist

Agent 可通过 `allowed_tools` 参数限制本次 Agent 可使用的工具：

~~~python
agent = Agent(
    provider=provider,
    tools=tool_registry,
    allowed_tools={"lookup", "read_file"},
)
~~~

allowlist 同时控制发送给模型的工具 Schema，以及本地实际执行时的二次校验。模型即使主动请求未授权工具，也会被拒绝。未传入 allowlist 时，默认允许 Registry 中所有已注册工具，以保持旧调用方式兼容。

## 5. 自动化测试与真实联调状态

默认测试不需要 API Key，也不会访问外网：

~~~bash
python -m pytest
python -m ruff check .
~~~

Provider 测试使用 Mock HTTP 响应验证请求路径、认证头、Schema 转换、工具调用往返序列化、配置优先级和异常响应处理。Runtime 测试覆盖事件顺序、run_id 关联、事件处理器故障隔离、最大轮数限制和工具 allowlist 强制执行。

**真实模型驱动的 Function Calling 闭环已由项目维护者在本地完成端到端验证（2026-11-23）。** 当时运行 `python examples/openai_tool_calling.py` 后，日志明确显示：

~~~text
Tool call requested: name=multiply arguments={'left': 23, 'right': 19}
Tool execution completed: name=multiply result=437 duration_ms=0.56
Final answer: 23 × 19 = **437**
~~~

因此，本次验证不仅确认模型请求和响应链路可用，也确认模型确实请求了本地 multiply 工具、Agent 执行并返回了结果，随后模型基于工具结果生成最终回答。此后为降低日志泄露风险，工具日志已调整为只输出工具名、耗时和错误类型；上面的原始日志仅作为历史验收证据。

真实联调记录是一次手动端到端冒烟验证，不代表所有网关、模型或网络环境均已兼容，也不替代持续集成测试。

## 6. 当前限制与安全边界

- HTTP 请求为同步调用，尚未实现流式输出、自动重试、指数退避、限流处理和 Token 用量统计。
- Tool Schema 校验仅覆盖常见类型、required 和 additionalProperties，不是完整 JSON Schema 实现。
- 工具在当前 Python 进程内同步执行，尚无沙箱、权限审批、资源隔离、强制执行超时或持久化恢复。
- 工具 allowlist 是工具名称级别的基础控制，不等同参数级授权、用户/租户 RBAC 或高风险操作人工审批。
- 生命周期事件默认不携带用户输入、工具参数或工具结果；事件接收器仍需遵守数据分级、脱敏和访问控制要求。
- Responses API 客户端会在同一进程缓存并复用工具调用回合的原始 output items；该缓存不具备跨进程持久化能力。
