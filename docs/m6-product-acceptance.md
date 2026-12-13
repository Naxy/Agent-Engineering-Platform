# M6 · V1.0 产品验收记录

2026-12-13。本轮验收代码为 `f715114954c700eb7dcd69f3dcf1ab6a138e3620`，基于远端 main `d3424bf`。环境为 Windows 10 19045、Python 3.14.10、SQLite 3.50.4、Chrome 159.0.8154.58、Playwright 1.66.0 和 Docker CLI 29.9.3。

## 浏览器联调

1. 逐一点击 Agent Console、Workflows 和 Knowledge Base 的六个导航链接，核对页面地址。
2. 在 Knowledge Base 新建 Travel Policy，将报销要求编辑为 itemized receipts，搜索 reimbursement 并记下来源 ID。
3. 注册 Policy Assistant 并绑定 `knowledge_search`、`memory_search`。保存 “Prefer a short summary.”，从 Agent 页面发起报销政策查询，核对返回的文档标题、来源 ID 和记忆内容。
4. 注册 Planner 和 Reviewer，建立包含 Planner、Policy Assistant、Reviewer 的三步 Workflow，并设置依赖。运行后核对 Policy Assistant 仍引用同一来源和记忆，Reviewer 汇总上游结果。刷新页面，从历史重开该运行并核对汇总。
5. 删除 Travel Policy，再次搜索 reimbursement，确认页面显示 “No matching documents.”

实测使用 Chrome 和真实本地控制台、工作线程及 SQLite。测试提供方按顺序调用两个工具，并根据实际工具返回构造引用；它还为 Planner 和 Reviewer 返回固定格式的响应。实时模型的工具选择与引用表现仍待验收。

本轮浏览器发现文档提交后列表未更新。清空按钮的 ID 覆盖了原生表单的 `reset()` 方法。修复后重跑上述步骤通过。

## 八项能力的证据与待验收项

| 能力 | 已有证据 | 待验收 |
| --- | --- | --- |
| Agent 生命周期 | 浏览器注册、绑定和运行，本地测试覆盖版本、取消和历史 | 在目标配置复测完整管理流程 |
| Workflow 生命周期 | 浏览器建立三步依赖、执行、查看结果和重开历史 | 联调过程中断与恢复 |
| Multi-Agent | 浏览器三角色依赖与汇总；同一代码上复跑 M4 本地基线，多角色与单 Agent 均通过 4 项检查，接管后 3 项完成 | 同一任务的实时模型多角色与单 Agent 对照 |
| Tool / MCP | 浏览器显式绑定知识与记忆工具；M5.3 GitHub 只读工具本地证据 | MCP 注册、授权和失败路径的产品演示 |
| Context / Memory / RAG | 浏览器新增、编辑、检索和删除；Agent 与 Workflow 使用相同来源和记忆 | 在目标模型配置变更后复测 |
| Runtime | Workflow 结果持久化并可在浏览器重开；[Spring 冒烟](v1-spring-runtime-smoke.md)已有本地取消和负载证据 | 在目标配置复测预算、审计和恢复 |
| 统一 API / UI | 三个控制台的六条导航及上述浏览器联调通过 | 从统一界面发起 Coding Agent 及审批 |
| 发布和演示 | [现有 wheel 与 Coding Agent 冒烟](v1-release-smoke.md)提供安装、失败后修复及备份续跑步骤 | 正式发布、完整部署演示及发布标签 |


## 本地测试

- 导航、控制台、知识库、Memory Store、工具绑定及 GitHub 只读工具专项测试 59 项通过。
- Multi-Agent 与 Coding Agent 相关测试 135 项通过、2 项跳过。
- `python -m ruff check .` 通过。
- `python -m pytest -q` 916 项通过、14 项跳过。Java 17+ JDK 不可用（1 项）、未配置预加载的 Alpine 镜像（10 项）、当前环境不允许创建符号链接（3 项）。

## 候选包冒烟

`3e21d94ec977ec3f14612199d0d18da658e41087` 上按 [发布冒烟步骤](v1-release-smoke.md)复测成功。隔离虚拟环境安装 wheel 后，比对 82 个 Python 和 HTML 文件。控制台重启后读回已完成运行，4 个客户端提交的 8 个任务全部完成。Coding Agent 固定回放验证退出码从 1 到 0，最终交付被接受。SQLite 备份恢复沿用原运行 ID，最终报告成功提交且源库保持一致。

## PR #153 最终代码复测

本轮本地复测的实际提交为 `c6a11f525c9e0ee0bdb221bf787b8aefad182034`。`153a04eb1ca39a005cef2d48e3b28ac1d51a2827` 随后补录了实时模型和回滚证据，仅修改文档。专项 59 项通过，Ruff 通过，全量 916 项通过、14 项跳过，跳过原因与前述测试一致。

PR 的 GitHub Actions Run `49107095758` 对应较早提交 `59648b3`，标记为 failure，test job 返回零条步骤记录。该运行未提供代码测试结果，本轮以明确受测提交的本地结果为依据。

使用项目根目录的模型配置与独立测试数据，通过 Chrome 创建并编辑知识文档、保存 Agent 记忆，以及分别发起 Agent 和 Workflow 运行。两次运行均观察到实时模型调用 `knowledge_search` 和 `memory_search`，输出包含两个分别保存在文档和记忆中的标记，并引用与预览完全一致的来源 ID。删除文档后，浏览器搜索无结果。

本地部署与回滚演练使用 `d3424bf` 和 `c6a11f5` 分别构建的 wheel，在两个隔离环境依次启动主干、候选版和主干，共用一份临时 SQLite 数据目录。候选版能读取旧版 Agent 与文档，回滚后能读取两版文档及候选版已完成的运行。Workflow 到知识库的链接随版本切换出现和消失。目标环境为本机，未接触生产。

## Coding Agent、Workflow、Multi-Agent 与 Trace

代码和发布冒烟脚本受测提交为 `e33b3fc6ebb7a821f7bdc61215aeef25269375ae`。复现使用 [候选包冒烟](v1-release-smoke.md) 的同一命令。

- 安装后的 Coding Agent 在独立 Git 工作副本完成失败到通过的修复。将两个运行 ID、退出码和验收状态作为 Workflow 输入，Implementation 和 Validation 并行执行，Reviewer 在上游结果提交后汇总。冒烟验证三个步骤的成功 Trace 和运行 ID，重启控制台后再次核对。
- 使用项目实时模型在 Chrome 复测三角色审查。汇总保留两个 Coding Agent 运行 ID 与验收状态，浏览器重新打开历史后保留三条步骤 Trace。Coding Agent 的启动和审批仍使用命令行，交付摘要由操作者传给 Workflow。
- 在同一临时 SQLite 数据副本依次运行 Trace 候选版、PR #153 wheel 和 Trace 候选版。回滚后 Workflow 内容可读，重新升级后三条 Trace 均读回。

## 本地发布候选

候选 wheel 为 `agent_engineering_platform-0.1.0-py3-none-any.whl`，SHA-256 为 `bc97bdfd550bebf548c646ebcb5b718ee7a3db4082828c20f48c8f714ef54368`。隔离安装后 82 个 Python 和 HTML 文件与受测源码一致。安装、重启、交付审查和回滚均在本机验证。集成分支专项 15 项通过，Ruff 通过，全量 916 项通过、14 项跳过。

本地候选保留现有包版本。正式发布标签仍待确认，MCP 授权的产品演示及剩余验收项继续以 Issue #152 跟踪。

## Runtime 复测

集成分支受测提交为 `cbab3869a29b0c22db2995901bbf822640faac6f`。Runtime、预算、审计、恢复及 Trace 专项 191 项通过，有 5 项因未配置预加载 Alpine 镜像跳过。Ruff 通过，全量 916 项通过、14 项跳过。

Chrome 使用可控测试提供方，让 Agent 在模型调用期间保持运行。通过页面取消，观察到 claimed → cancelling → cancelled，确认未发布输出。重启控制台后按运行 ID 重新打开，状态仍为 cancelled；SQLite 干预历史保留一条由 `local-console` 发起的取消记录。预算与恢复本轮以专项测试为证据，统一界面的预算展示与完整故障恢复演示仍待验收。
