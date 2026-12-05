# Phase 9 · Coding Agent 宿主接入

`CodingHostService` 提供可嵌入的 Python 接口。每个仓库使用独立的 SQLite
数据库和宿主配置。同一个仓库的提交方、审批方和 worker 可以分别打开该数据库。

| 接口 | 行为 |
| --- | --- |
| `submit(run_id, request)` | 生成并保存待审批方案，返回其指纹和可审阅内容。 |
| `load_proposal(run_id)` | 读取已保存的方案。 |
| `approve(run_id, ...)` | 校验已审阅指纹，保存宿主提供的显式审批，然后发布到队列。 |
| `load_status(run_id)` | 返回运行阶段、版本、方案指纹和可选的队列状态。 |
| `load_report(run_id)` | 读取已提交的终态报告。 |

宿主负责认证审批者和检查访问权限。调用方传入的 `approved_by` 应来自宿主
已认证的身份。批准的路径和验证配置可以缩小方案范围。方案审批后由现有的
`host.dispatcher` 执行，沿用租约、补丁和验证边界。通用异步 Agent 的 HTTP 入口见
[Spring Boot 宿主](spring-host.md)。

## JSON 宿主接口

`CodingHostJsonAdapter.handle(message, principal)` 接收 UTF-8 请求并返回 JSON 字节。
版本 1 提供 `submit`、`proposal`、`approve`、`status` 和 `report`。例如：

```json
{"version":1,"id":"lookup-1","method":"status","params":{"run_id":"run-123"}}
```

响应包含同一个请求 ID，以及 `result` 或稳定的 `error` 代码。审批请求发送
`expected_fingerprint`，并可选择 `write_scopes` 和 `validation_profiles`。
适配器从宿主传入的 `CodingHostPrincipal` 获取审批人和允许的方法。
调用方的 JSON 字段不能更改身份、权限或仓库。宿主需要在调用前完成身份验证，
并决定是否开放包含源码差异的 `report` 权限。

`serve_json_lines(source, destination, principal)` 可接入宿主创建的二进制管道，
每行一条请求和一条响应。请求上限为 64 KiB，超限会返回错误并结束该会话。
Java 17+ 示例使用本地进程管道连接这个接口。Java 负责消息分帧、单次请求超时和子进程
收尾，Python 宿主负责权限和任务生命周期。运行示例需要已安装本项目的 Python：

```powershell
java examples/java/CodingHostPipe.java python examples/durable_coding_end_to_end.py --json-lines
```

标准输入和输出保留给 JSON Lines，诊断信息走标准错误。可以依次发送 `submit`、
`proposal`、`approve` 和 `report`。审批时沿用提交返回的指纹，关闭标准输入后
等待子进程退出。示例使用临时仓库、假模型和预配置的演示身份。实际接入时，宿主
负责提供认证身份和可信的 Python 启动命令。

跨进程验收覆盖直接连接 Python 和经 Java 中继两条路径。测试默认从 PATH 查找
Java，也可通过 `AEP_JAVA` 指定 JDK 的 Java 可执行文件。

提交在方案保存前中断时，可使用同一运行 ID 和请求重试。审批已保存而发布失败时，
状态会显示已批准且没有队列项。以同一审批人、指纹、范围和验证配置重试
`approve` 即可发布现有决定。待审批阶段不领取执行任务。

## 本地验收

```powershell
python examples/durable_coding_end_to_end.py
python examples/durable_coding_end_to_end.py --review
python -m pytest -q tests/test_coding_host.py tests/test_durable_coding_example.py
```

在审阅模式输入 `approve` 后，示例才会发布并执行。测试覆盖重新打开数据库后的
方案读取、过时指纹和扩大范围的拒绝、审批提交后发布失败的恢复，以及终态报告读取。
