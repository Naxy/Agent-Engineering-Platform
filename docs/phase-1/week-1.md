# Phase 1 · Week 1：LLM Client 与 Tool Calling

## 本周目标

建立可运行的 Python Agent 基础工程，理解并实现模型交互、统一消息结构和最小工具调用闭环。

## 已实现范围

- Message / ToolCall：与 Provider 解耦的消息模型。
- LLMProvider：可替换的模型提供方协议。
- OpenAICompatibleChatClient：基于 Python 标准库的 Chat Completions HTTP 客户端。
- OpenAIResponsesClient：Responses API HTTP 客户端。
- FunctionTool / ToolRegistry：工具定义、Schema 导出、参数基础校验和执行。
- Agent：有最大轮数限制的单 Agent 工具调用循环。
- Agent Runtime Foundation：run_id、结构化运行结果、生命周期事件和可选工具 allowlist。
- 运行日志记录工具名、耗时和错误类型；生命周期事件默认不包含原始参数及结果。
- Fake Provider 测试：不需要真实 API Key 即可验证核心流程。

## 环境准备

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

## 配置真实模型

复制仓库根目录的 .env.example 为 .env，填写 OPENAI_BASE_URL、OPENAI_MODEL 和 OPENAI_API_KEY。示例通过 python-dotenv 自动加载；真实 .env 不得提交到 Git。

Chat Completions 客户端也支持 LLM_API_KEY、LLM_BASE_URL 和 LLM_MODEL，且 LLM_* 优先于 OPENAI_*。

当前真实模型示例调用 /chat/completions。若网关仅支持 Responses API，应使用 OpenAIResponsesClient 并确认模型支持对应工具调用协议。

## 联调状态

**真实模型驱动的本地工具调用闭环已验证通过（2026-11-23）。**

项目维护者运行 `python examples/openai_tool_calling.py`，当时观察到完整日志：

~~~text
Tool call requested: name=multiply arguments={'left': 23, 'right': 19}
Tool execution completed: name=multiply result=437 duration_ms=0.56
Final answer: 23 × 19 = **437**
~~~

该结果验证了完整链路：

1. 模型发出 `multiply(23, 19)` Function Calling 请求。
2. Agent 在本地执行注册的 multiply 工具，得到 `437`。
3. 工具结果被交回模型，模型生成最终回答。

这是一轮真实模型与当前网关配置下的手动端到端冒烟验证，不代表所有模型和网关均已验证兼容，也不替代自动化测试。后续 Runtime 安全加固已收敛日志字段，不再默认打印工具参数和执行结果。

## 当前边界

- 本阶段实现的是 Runtime Foundation，不是生产级 Runtime。
- Schema 校验覆盖常用 JSON 类型与 required / additionalProperties，不等同完整 JSON Schema 校验。
- 工具执行目前是同步进程内调用，没有沙箱、并发隔离、强制执行超时或人工审批。
- HTTP 客户端暂未实现流式响应、重试、熔断和 Token 用量统计。
- 工具 allowlist 是工具名称级别的基础控制，不等于参数级授权或高风险操作审批。
- 真实 Provider 冒烟测试不等于所有模型和网关均已验证兼容。

## 验收标准

1. 无 API Key 时，单元测试可完整验证 Tool Calling 闭环。
2. Agent 能根据模型 ToolCall 找到工具并执行。
3. 工具参数缺失、类型不匹配、未知工具会被拒绝。
4. Agent 有最大轮数限制，不会无限循环。
5. 真实模型凭据仅通过环境变量或本地未跟踪的 .env 提供。
6. 真实联调时能通过运行日志辨认工具执行过程；历史端到端记录可证明真实模型工具调用闭环。

**Week 1 真实模型工具调用闭环：验收通过。**
