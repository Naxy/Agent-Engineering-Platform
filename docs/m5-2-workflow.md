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
