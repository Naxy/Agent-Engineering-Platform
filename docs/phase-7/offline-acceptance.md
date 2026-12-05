# Phase 7 离线验收

示例使用固定的假模型响应、临时工作区和独立 SQLite 数据库。它通过生产
`CodingPlanPlanner`、`LLMCodingPatchGenerator` 和持久化 dispatcher 执行。
运行示例不需要凭据或网络，退出时会清理临时目录。

## 运行

```powershell
python -m pip install -e ".[dev]"
python examples/durable_coding_end_to_end.py
python examples/durable_coding_end_to_end.py --review
```

默认仅输出 `proposal` 和 `approval_required`，原始文件内容保持不变。
`--review` 会等待操作者审阅本次输出的实际方案。输入 `approve` 才允许修改
临时样例中的 `src/greeting.py` 并运行固定的 `check-greeting` 验证配置。
拒绝或关闭输入会结束示例。提交时持久化本次生成的准确方案与审批快照。
输出使用逐行 JSON。审批后的最后一行包含从 SQLite 重新读取的终态报告，
其中包括任务结果、验证证据和已确认写入的 diff。

示例中的固定审批范围仅适用于样例。接入真实仓库时，宿主应先展示实际方案，
再获取和绑定人工决定。生产接入契约见 [Durable Coding Agent integration](durable-coding-handler.md)。

## 验收证据

| Phase 7 验收项 | 可复验的证据 |
| --- | --- |
| 1、3、8 · 修改前查看计划、默认只读、离线运行 | `tests/test_durable_coding_example.py` 通过独立进程运行仅规划、拒绝、批准三条路径，并验证临时目录清理。 |
| 2、4 · 工作区边界与不可信内容 | `tests/test_repository_workspace.py`、`tests/test_patch_application.py`、`tests/test_coding_plan.py` 和 `tests/test_llm_patch_generator.py` 覆盖路径限制、审批范围与不可信输入。 |
| 5 · 只运行命名验证配置 | `tests/test_validation.py` 覆盖配置注册、审批、参数和输出限制。样例使用固定配置执行真实本地检查。 |
| 6 · 可审阅的报告 | 样例报告包含任务状态、改变的文件、验证结果和有上限的 diff。`tests/test_coding_run_handler.py` 验证报告重读与 diff 边界。 |
| 7 · 中断、接管和未知副作用 | `tests/test_coding_run_handler.py` 和 `tests/test_coding_run_operational.py` 使用独立进程验证租约到期、陈旧所有者拒绝、补丁核对以及验证和报告恢复。详见 [SQLite operational acceptance](durable-operational-acceptance.md)。 |

验收范围为单机 SQLite 和本机文件系统。符号链接用例依赖运行主机允许创建
符号链接。验证进程树的停止证据仍由宿主提供。
