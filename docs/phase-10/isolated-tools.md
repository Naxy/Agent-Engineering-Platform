# Phase 10.2 · 通用工具命令隔离

宿主用 `IsolatedCommandTool` 将一个固定的、使用容器配置的 `ValidationProfile`
注册为同步或异步 Agent 工具。现有注册表继续检查工具参数和运行级工具白名单。

```python
tool = IsolatedCommandTool(
    workspace,
    sandboxed_profile,
    description="Inspect a value using a host-configured command",
    parameters={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": False,
    },
)
registry.register(tool.as_async_function_tool())
```

同步注册表使用 `as_function_tool()`。工具在 Agent 执行上下文中运行，
可使用既有执行账本记录调用及结果。容器只接收宿主固定的 argv、已声明的只读
快照，以及 `/workspace/.aep-tool-arguments.json` 中的模型参数。该文件路径保留给
适配器。工具镜像中的程序可以读取该 JSON 文件。参数默认限制为 16 KiB，
并计入快照大小上限。

返回值包含状态、退出码、受限的 stdout、stderr 和截断标记。非零退出、超时和后端
拒绝会通过工具结果反馈。容器名由执行上下文的幂等键确定，可在宿主排查。异步取消
会等待已启动的容器执行与清理流程退出，再向上层传播取消。

适配器适用于宿主明确配置的命令工具。现有进程内工具保留各自的执行方式。
容器权限、超时和宿主故障恢复约束沿用 Phase 10.1。
[容器配置与隔离边界](validation-isolation.md)
