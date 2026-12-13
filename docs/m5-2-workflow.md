# M5.2 · 浏览器 Workflow

在同一个本地控制台把已经登记的 Agent 组合成可运行的流程。每一步绑定具体
Agent 版本并声明前置步骤。前置输出持久化后才会传给下游，失败会阻断依赖链。
运行记录保存 Workflow 版本、输入、步骤快照、结果和错误。

## 复现

按 [Agent Workspace 启动说明](m5-agent-console.md) 启动 Demo 控制台。
在 Agent Console 创建两个 Agent，名称分别为 `Calculator` 和 `Reviewer`。
给 Calculator 勾选 calculator，给 Reviewer 填写复核说明。

1. 打开 **Workflows**，填写名称 `Invoice review`。将 `step1` 命名为
   **Calculate subtotal with tax** 并绑定 Calculator。
2. 点击 **Add step**，将 `step2` 命名为 **Review total** 并绑定 Reviewer，
   在前置步骤字段填 `step1`。保存。
3. 输入 `Calculate: (1250 + 875) * 1.08` 并启动。Calculator 给出
   `2295.0`，第二步收到第一步输出。Demo 提供方会回显该输入。
4. 以 `Calculate: 1 / 0` 再运行一次。第一步报告失败，复核步骤显示阻断。
5. 修改 Workflow 并保存新版本。使用同一数据目录重启，从历史重新打开原运行，
   核对原 Workflow 版本、步骤和结果仍在。

相同表单可在配置真实模型后使用。Agent 指令、工具许可及版本来自登记定义的快照。
控制台在既有 SQLite TaskPlan 与租约边界恢复未完成的任务。已完成步骤直接复用；
在获得新租约后，被中断的步骤可能重跑。此切片使用既有的本机只读工具。

API 使用与页面相同的数据。`GET/POST /api/workflows` 列出与创建定义，
`POST /api/workflows/{id}` 追加版本，要求携带整数 `base_version`。
`GET/POST /api/workflows/{id}/runs` 查询最近 50 条运行或提交；
提交包含 `run_id`、`version` 和 `goal`。同运行 ID 与相同输入幂等。
`GET /api/workflows/{id}/runs/{run_id}` 返回输入、各步骤与末端步骤输出。

## 验收记录

受测提交 `9f967a2ba3d6e98b290fa71df1db5c685a04f03e`。Windows 10 19045、
Python 3.14.10、SQLite 3.50.4。使用从干净 checkout 构建的 wheel、
Playwright 1.66.0 和 Edge 159.0.4402.55。

| 浏览器场景 | 结果 |
| --- | --- |
| 计算及复核 | `a15e4b14c0b7414c8c6f2db94d249dad`，第二步收到 `2295.0` |
| 首步失败 | `5e0aa55c70a844508d6e00bf088ff82b`，下游阻断 |
| 保存 v2 后重启 | 两条历史仍为 v1，原来的两步和结果可重开 |
| 真实模型计算及复核 | `a649901be8b04fcd9a3e887219f680f9`，两步完成并返回 `2295` |

真实模型首轮的复核失败，运行 `6b4a5e7ffd6f422888c953439b2895ee` 保留在历史。
复核输入单独验证通过后，用同一 Workflow 再次提交成功。首轮提供方异常的具体原因未确认。

后端专项测试覆盖依赖环拒绝、幂等提交、旧版本冻结、持久化后续跑和失败阻断。
`python -m pytest -q tests/test_console_workflows.py tests/test_agent_console.py tests/test_console_tool_binding.py tests/test_multi_agent.py tests/test_task_execution.py`
通过 46 项。

配置 JBR 25.0.4.1 和 Docker 本机 Alpine 3.20 镜像后，`python -m pytest -q`
通过 881 项、跳过 3 项，均为 Windows 符号链接权限限制。Ruff 通过。
GitHub Actions 未运行。

使用同一 wheel 运行 `examples/v1_release_smoke.py` 通过，核对 78 个包文件。
既有控制台并发 8/8、重启恢复和 Coding Agent 的失败修复及备份恢复均通过。
