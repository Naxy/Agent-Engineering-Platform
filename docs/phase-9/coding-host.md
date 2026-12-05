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
`host.dispatcher` 执行，沿用租约、补丁和验证边界。网络协议与 Java 接入属于
后续的宿主适配工作。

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
