# M3 交付报告

2026-12-12。产品入口为 `python -m agent_engineering.coding_workflow`。
用法和可重复运行的演示见 [用户指南](m3-coding-workflow.md)。

## 真实开发任务

本案例从远端 main 的 `29d09e982e7e736648c25b8fad174c5d8e764298`
克隆独立副本。需求是让 `MetricPoint` 直接构造时拒绝重复标签键，
包括同键不同值的输入，同时保留已有校验、公共 API 和排序行为。
Agent 读取 `metrics.py`，生成计划与写入范围，执行审批通过的补丁，运行同一个
独立契约检查，生成 Git diff 后完成审查与验收。

实时模型和固定回放分别执行该任务。回放的首次产物只检测重复键值对，
因此测试以退出码 1 结束，并报告 `duplicate label key must be rejected: ('status', 'other')`。
修复计划使用失败输出和首次修改后的快照，将比较单位改为键。相同命令随后返回 0，
包含同键同值、同键不同值和合法标签排序检查。两次运行的 SQLite 队列状态均为
`completed`，业务状态依次为 `failed` 和 `succeeded`，均持久化最终报告。

[执行记录](m3-execution.jsonl) 包含两组运行的自然语言需求、审批对应的
计划指纹、Git diff、测试退出码及输出、SQLite 操作状态与最终验收。
为便于复现，两组验收使用脚本输入审批与接受指令。记录中的机器路径已替换。

## 受测提交

- M3 平台实现：`8f4d7034f0c4bcd4f34c059878c33d0085c76a82`。
- 实时模型案例：`0e6fbbdbf3c5c9c310fcec1825da9da6659baa8f`，从正式 CLI
  运行，首次通过，在独立副本中提交后复跑契约检查和指标模块测试，契约通过，7 项测试通过。
- 回放案例：`f5bca8c9f0662e8e4da443cb882e5efa2fc0f678`，在独立副本中提交后运行
  `python -I <demo>/check.py` 和 `python -m pytest -q tests/test_metrics.py`，契约通过，7 项测试通过。

## 平台本地验收

Windows 10 19045，Python 3.14.10，SQLite 3.50.4，Git 2.56.1.windows.1，
Docker 29.9.3。Java 和 Maven 在当前命令环境中不可用。

| 命令 | 结果 |
| --- | --- |
| `python -m pytest -q tests/test_coding_host.py tests/test_coding_run_handler.py tests/test_llm_patch_generator.py tests/test_durable_coding_example.py tests/test_metrics.py` | 37 通过 |
| `python -m pytest -q` | 853 通过，14 跳过 |
| `python -m ruff check .` | 通过 |

全量跳过原因是缺少 Java 17+ JDK（1），缺少 `AEP_VALIDATION_DOCKER_IMAGE`
预加载测试镜像配置（10），Windows 宿主未允许创建符号链接（3）。
GitHub Actions 未运行。平台受测提交之后的改动仅含文档和执行记录。

案例提交位于演示副本，执行记录中的 Git diff 可在基线重放。平台分支交付
工作流和演示代码。仓库改动在独立副本中保留，更新 main 和部署均未执行。
