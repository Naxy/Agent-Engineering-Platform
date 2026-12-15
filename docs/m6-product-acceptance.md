# M6 · V1.0 产品验收记录

2026-12-15 更新：M6-E 统一 Release Candidate 受测 main SHA `28e15596498b1abe62a4f2c8a941d348aaa01aa5`（PR #176 已合并）。该 SHA 的 Python Quality 与 Spring Host Quality 均通过，覆盖 Agent Console 共享租户预算、浏览器旅程、完整安装包、Spring 预算 E2E、备份恢复及预算感知升级/回滚。Windows 本地证据仍以 2026-12-14 的历史验收为准；本轮 hosted Ubuntu + Chromium 证据不外推为 Windows 或生产部署通过。

2026-12-13。本轮验收代码为 `f715114954c700eb7dcd69f3dcf1ab6a138e3620`，基于远端 main `d3424bf`。环境为 Windows 10 19045、Python 3.14.10、SQLite 3.50.4、Chrome 159.0.8154.58、Playwright 1.66.0 和 Docker CLI 29.9.3。

## 浏览器联调

1. 逐一点击 Agent Console、Workflows 和 Knowledge Base 的六个导航链接，核对页面地址。
2. 在 Knowledge Base 新建 Travel Policy，将报销要求编辑为 itemized receipts，搜索 reimbursement 并记下来源 ID。
3. 注册 Policy Assistant 并绑定 `knowledge_search`、`memory_search`。保存 “Prefer a short summary.”，从 Agent 页面发起报销政策查询，核对返回的文档标题、来源 ID 和记忆内容。
4. 注册 Planner 和 Reviewer，建立包含 Planner、Policy Assistant、Reviewer 的三步 Workflow，并设置依赖。运行后核对 Policy Assistant 仍引用同一来源和记忆，Reviewer 汇总上游结果。刷新页面，从历史重开该运行并核对汇总。
5. 删除 Travel Policy，再次搜索 reimbursement，确认页面显示 “No matching documents.”

实测使用 Chrome 和真实本地控制台、工作线程及 SQLite。初始浏览器联调使用确定性测试提供方；后续在同一 PR 的代码提交 `c6a11f5` 上，另以项目配置的实时模型分别运行 Agent 和 Workflow，均观察到模型调用 `knowledge_search` 与 `memory_search`，并引用与浏览器预览一致的来源 ID。Planner 和 Reviewer 的固定格式响应仅用于确定性 Workflow 验收。

本轮浏览器发现文档提交后列表未更新。清空按钮的 ID 覆盖了原生表单的 `reset()` 方法。修复后重跑上述步骤通过。

## 八项能力的证据与待验收项

以下八项产品验收均标为 PARTIAL。Windows/Chrome 主旅程已通过，表中列出了各项仍待验证的场景。

| 能力 | 已有证据 | 待验收 |
| --- | --- | --- |
| Agent 生命周期 | 浏览器注册、绑定和运行，本地测试覆盖版本、取消和历史 | 在目标配置复测完整管理流程 |
| Workflow 生命周期 | 浏览器建立依赖 DAG；M6-E Chromium 实际创建并执行两 Agent 依赖 Workflow、查看 Trace、从 Unified Runs 打开；进程崩溃恢复矩阵覆盖 TaskPlan 创建前、持久化后未关联、关联后未领取、步骤执行中租约过期、结果提交后外层收尾前 | 在目标 RC 上复核崩溃恢复后的用户可见状态，并验证取消/重试边界 |
| Multi-Agent | 浏览器三角色依赖与汇总；同一代码上复跑 M4 本地基线，多角色与单 Agent 均通过 4 项检查，接管后 3 项完成 | 目标配置下复核同一旅程 |
| Tool / MCP | M5.3 GitHub 只读工具；M6-C stdio MCP 注册、Agent 显式绑定、Workflow 继承版本授权、超时/错误/大小边界及 OS 权限信任边界；M6-E Chromium 通过本地 FastMCP stdio 子进程真实执行 `mcp_inventory` 并核对 SKU/库存结果 | 在目标 RC 环境复测服务异常、超时、工具授权与 OS 权限边界 |
| Context / Memory / RAG | 既有 Windows/Chrome 联调验证 Knowledge 文档新增、编辑、检索、删除及 Memory/RAG 来源 ID；M6-E Chromium 实际通过 UI 保存并搜索 Knowledge 文档、Agent 私有 Memory，并分别由绑定工具的 Agent 检索返回 | 扩展上下文边界、长任务及跨 Agent 权限隔离场景验收 |
| Runtime | 预算范围 B 已实现：standalone Agent Console 每个 data directory 对应一个 host-owned tenant root，所有 Agent ID/版本及 Workflow provider steps 共享额度；多租户 API 仍由 Spring Host + Durable Worker 提供。Agent provider 调用与 Worker lease/checkpoint 同库 fencing，Workflow provider 调用与 task lease 同库 fencing；支持 admission、actual usage settlement、并发/额度控制、预算 UI、最近 20 条只读审计及 8 库完整备份/恢复。PR #176 在统一 RC SHA `28e1559` 验证 budget-aware release rollback：同一 tenant root 的 committed requests 从 1→2→3，回滚后仍能运行并结算，reserved=0 | PARTIAL：CI 已覆盖跨租户隔离（`test_budget_binding_is_host_scoped_tenant_isolated_and_persistent`）、expected-version 策略变更（`test_operator_policy_change_preserves_usage_and_requires_expected_version`）、损坏账本 fail-closed（`test_reopen_rejects_schema_drift_without_repair`）及 Console identity 不可重指派（`test_console_budget_identity_cannot_be_silently_reassigned`）；本机 Spring 预算部署和 Agent Console 回滚演练已通过。降级到 pre-budget wheel 只允许离线只读检查，预算感知版本间回滚可继续 enforcing shared tenant root |
| 统一 API / UI | 统一 RC SHA `28e1559` 的真实 Chromium `160.0.8195.19` 旅程通过 12 项断言：Agent 注册与 v2、MCP stdio、Knowledge、Agent 私有 Memory、绑定工具检索、依赖 Multi-Agent Workflow/Trace、Unified Runs、shared tenant budget/audit、budget backup/restore；浏览器 budget 显示 10 committed requests、120/80 tokens、280 cost units、0 reserved | Windows/Chrome 已复测主旅程和备份恢复；剩余场景须按对应能力核对 |
| 发布和演示 | PR #169–#176 在同一 main RC SHA `28e1559` 上通过 Python Quality 与 Spring Host Quality；wheel SHA-256 `0730877d…c1f3127`，Spring JAR SHA-256 `74e5ca98…115670eb`；Maven verify、Spring 预算 E2E、安装/重启/并发、Coding Agent、备份恢复、Chromium 12 项及预算感知升级/回滚均通过 | 本机部署与回滚演练已通过；验证范围为本机 Windows 与隔离测试数据 |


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

本地部署与回滚演练使用 `d3424bf` 和 `c6a11f5` 分别构建的 wheel，在两个隔离环境依次启动主干、候选版和主干，共用一份临时 SQLite 数据目录。候选版能读取旧版 Agent 与文档，回滚后能读取两版文档及候选版已完成的运行。Workflow 到知识库的链接随版本切换出现和消失。目标环境为本机，未接触生产。PR 后续 `153a04e` 与 `ba90b0f` 仅更新验收文档，不改变受测代码。


## M6 增量：统一运行历史中的 Workflow Trace（PR #154）

- Workflow 执行复用现有 `SQLiteTraceStore`，与 Workflow 任务数据共用本地 SQLite 文件。
- Multi-Agent Coordinator 在 Workflow 执行时记录 execution、scheduler 和 task spans；trace 写入失败不改变任务执行结果。
- Workflow run detail 返回 `execution_id`，控制台提供只读 `GET /api/traces/{trace_id}`。
- Workflow 页面展示执行 span 的名称、类型、状态、开始时间、耗时及脱敏属性；前端通过 `textContent` 写入文本，避免将 trace 属性解释为 HTML。
- 新增测试覆盖持久化父子 span、Trace HTTP API 脱敏和 UI 安全渲染。
- 本提交在 Windows 10、Python 3.14.10 上通过本地验收。统一历史、Workflow Trace 和导航专项 9 项通过，Ruff 通过，全量 922 项通过、14 项跳过。跳过原因是 Java 17+ JDK 不可用（1 项）、未配置预加载的 Alpine 镜像（10 项）和符号链接权限受限（3 项）。
- Chrome 159.0.8154.58 使用本地 Demo 提供方，从 Agent Console 打开 Runs，分别检查 Agent 与 Workflow 详情，并验证 Workflow 的任务 Trace 和切换回 Agent 后的面板状态。


### M6-A Coding Agent unified history — PR #157

Commit tested by GitHub Actions and local acceptance: `fcee103757867c62af6945d2030995358bfdc626`; base main: `b1d88d91d9cba2ecb31c03df777a72461188d48d`.

- Added a read-only projection over the existing durable Coding Agent SQLite database; no new database or schema initialization.
- Host configuration: `AEP_CODING_RUN_DATABASE` (existing database file) and `AEP_CODING_REPOSITORY_ID` (repository identity). Missing configuration or file disables the feature and does not create a database.
- Lists at most 100 runs, scoped to the configured repository. Detail exposes run status/phase and final-report counts only; raw prompts, diffs, changed paths, validation output and report text are not returned.
- Read path uses SQLite read-only mode. It does not dispatch, mutate run state, acquire leases or perform workspace operations.
- Added unit tests for disabled/missing database, repository isolation, malformed records, report redaction and authenticated HTTP list/detail APIs.
- GitHub Actions Run [49288926488](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49288926488): **931 passed, 10 skipped**, Ruff passed. Environment: GitHub-hosted Ubuntu, Python 3.11. The 10 skipped tests require a preloaded Docker validation image (`AEP_VALIDATION_DOCKER_IMAGE`).
#### Windows 与 Chrome 验收（2026-12-14）

- 环境为 Windows 10 19045、Python 3.14.10、SQLite 3.50.4、Chrome 159.0.8154.58 和 Docker CLI 29.9.3。统一 Runs、Coding Agent 历史、Workflow Trace 和导航专项共 14 项通过，Ruff 通过。
- 将控制台配置指向此前 M3 实时模型验收留存的 Coding Agent SQLite 库。列表及详情 HTTP 接口返回原有成功运行（ID 前缀 `f020dfc6`），其报告摘要与源库一致，共 1 项任务、1 个变更文件、1 项验证。验收前后源库 SHA-256 一致。
- 使用 Playwright 驱动本机 Chrome，通过页面注册 Agent、保存单步骤 Workflow 并启动两者。在独立临时工作区运行真实控制台、工作线程和 SQLite，模型响应使用本地 Demo 提供方。两个原有控制台可从历史打开结果，Workflow Trace 可查看。
- 从 Workflow 页面导航到统一 Runs，按时间检查三类运行，逐条打开详情并刷新列表。Coding Agent 详情仅包含运行元数据与报告统计，Workflow 详情显示 Trace。浏览器未捕获页面脚本异常。
- `python -m pytest -q -rs` 全量复测 927 项通过、14 项跳过。跳过原因包括缺少 Java 17+ JDK（1 项）、未配置预加载 Alpine 验证镜像（10 项）及符号链接权限受限（3 项）。首轮全量测试有 1 项失败，既有 Coding Agent 进程恢复测试在冲突重试时仍观察到已领取的队列条目，未得到预期的重试或死信状态。未修改该路径，第二轮全量通过。
- 上述验收针对当时的 Draft PR #157。该 PR 随后合入 main（`9618dad`）。

## M6-B 本地集成旅程（2026-12-14）

受测提交为 `a796325f74f87a48c92425c9af774fc3aba822c2`，以 Draft PR #157 为开发基线。使用 Windows 10 19045、Python 3.14.10、SQLite 3.50.4 和 Playwright 驱动的 Chrome 159.0.8154.58。控制台、工作线程、工具执行、检索、队列与 SQLite 均在本机运行。模型响应使用确定性提供方，以便控制工具调用和取消时间。实时模型的 Memory/RAG 证据见 PR #153。

### 复现步骤与观察结果

1. 在隔离工作区打开 Knowledge Base，新增 Travel policy 文档，内容为 “Expense reimbursement requires source-marker-927.”。搜索 `reimbursement`，记录预览中的 Source ID。
2. 注册 Policy assistant，显式选中 `knowledge_search` 和 `memory_search`。保存 “Preferred formatting is memory-marker-927.”，运行该 Agent。检查两个工具返回的内容和预览中的 Source ID。测试提供方在首次完成调用中请求两项检索，在第二次调用中输出工具结果供核对。
3. 注册 Reviewer，创建两步骤 Workflow，第二步依赖第一步 `step1`。第一步使用 Policy assistant，第二步输出接收到的上游内容。提交同类任务，核对最终输出中的两个标记和同一 Source ID。两次调用均通过控制台注册的真实检索工具读回数据。
4. 配置已有 M3 Coding Agent 数据库，在 Runs 中查看 Agent、Workflow 和 Coding Agent 共三条记录。检查 Workflow Trace 和 Coding Agent 最终报告摘要。
5. 从 Agent 控制台另发起一次运行。测试提供方在完成调用中等待，浏览器确认运行进入 `claimed` 后点击 Cancel run，观察 `cancelling`。解除等待后确认状态为 `cancelled`，结果为空，提供方迟到的输出未发布。
6. 关闭控制台和工作线程，在同一 SQLite 工作区重新实例化并启动控制台和工作线程。打开 Runs，确认四条记录仍可见，取消状态仍可查询，Workflow 结果可读且 Trace 仍可展开。浏览器未捕获页面脚本异常。

统一 Runs、Coding Agent 历史、Agent、工具绑定、Workflow 和 Trace 专项共 34 项通过，Ruff 通过。Windows 全量 `python -m pytest -q -rs` 927 项通过、14 项跳过，分别因 Java 17+ JDK 缺失（1 项）、预加载 Alpine 镜像未配置（10 项）和符号链接权限受限（3 项）。

本轮关闭 M6 跟踪任务 #152 的集成旅程验收项。MCP 注册与授权、目标配置下预算与审计、运行中断后的 Workflow 恢复和发布候选的目标环境演示仍待验证。

## M6-C 本地 MCP 工具验收（2026-12-14）

开发基线为 `718628e`。Windows 10 19045、Python 3.14.10、Chrome 159.0.8154.58、MCP Python SDK 1.30.0。

- 操作者在 JSON 中注册测试服务的库存查询工具，浏览器的工具目录显示该工具，未注册的服务端工具未出现在目录中。通过现有表单分别创建未绑定和已绑定的 Agent。
- 在真实控制台与 stdio 子进程之间执行实际 MCP 握手和调用。已绑定 Agent 返回测试 SKU 及库存 7，未绑定 Agent 没有调用子进程。模型响应由测试提供方生成。
- 浏览器验证服务端异常令运行失败，页面只显示简短的执行错误。专项测试进一步验证直接调用时拒绝无授权工具和不符合 Schema 的输入，并覆盖超时、服务端错误与超限结果。
- Windows 全量 `python -m pytest -q -rs` 在安装 MCP 可选依赖的环境通过，共 932 项通过、14 项因环境条件跳过。MCP、工具绑定和 Workflow 专项 24 项通过，Ruff 通过。
- 集成范围为操作者配置的本地 stdio 服务和显式列出的只读工具。参见 [配置及复现步骤](../README.md#本地-mcp-工具)。


## M6-D Runtime 预算、审计与 Workflow 崩溃恢复（2026-12-14）

受测主干基线：`db1145b6194280abfa836aad8d9cf2052f93cd77`；预算策略变更最终 PR head：`488abf5ecd12303d67dbdecb8463f66b1d7a0d39`，合并至 main 的提交：`4989e4afc7a42cc7fb00e3369b2360575c1d0a24`。

### Runtime 预算与审计

- PR #164 将宿主控制的模型价格、Token 估算和租户根额度接入 Durable Worker。租户与操作者身份来自可信队列元数据；预算账本与 Worker Lease / Checkpoint 共用 SQLite 数据库；预算准入、结算及恢复遵循既有 fencing。策略漂移 fail closed。
- PR #165 增加 Spring 认证只读预算审计 API：要求 `BUDGET_READ` 和有效租户成员关系；只读数据库访问；分页上限 100；跨租户 reservation 返回 404；损坏账本返回 503。
- PR #167 增加租户根账户的版本化策略变更。操作者必须提供 expected version；变更前校验账户与 reservation 历史；拒绝 pending / outcome-unknown reservation，拒绝低于已累计用量的限额；保留 committed / reserved 使用量，原子递增版本并追加 configure 事件。策略变更通过显式本地运维 CLI 完成，不新增 HTTP 写接口。
- 预算策略变更受测 PR head `488abf5` 的 GitHub Actions Python Quality 和 Spring Host Quality 均成功。此前 #164 Python Quality 为 938 passed / 15 skipped；#165 Python Quality 为 942 passed / 15 skipped，Spring Maven BUILD SUCCESS；#166 恢复矩阵 Python Quality 为 945 passed / 15 skipped，Ruff 通过。各数字对应各自受测 SHA，不代表合并后当前 main 的全量 Windows 验收。

### Workflow 进程中断与恢复

- PR #162：任务结果已经持久化、外层 Workflow finished 标记尚未写入时进程退出；重启后读取既有结果并完成外层收尾，不重复执行已提交步骤。
- PR #163：TaskPlan 已持久化但 Workflow execution_id 尚未关联时进程退出；重启后幂等重新注册，只保留一个 TaskPlan。
- PR #166：补齐创建 TaskPlan 前、execution_id 已关联但尚未领取、步骤执行中租约过期并接管等边界。
- 对外部调用结果未知的中断，允许外部调用重试；验收保证的是 fencing 下单一持久化结果发布，不宣称外部副作用 exactly-once。
- PR #166 的 Actions Run `49309540336` 成功，945 passed / 15 skipped，Ruff 通过。

### 仍待 V1.0 Release Candidate 验收

上述是合并 PR 的增量验收，不替代当前 main 的综合验收。统一八项能力仍需在同一个 Release Candidate 上完成集成浏览器旅程、租户预算端到端验证、干净 wheel / Spring JAR 构建安装、升级与回滚，并记录实际受测 SHA、环境及跳过原因。跟踪任务：[M6-E #168](https://github.com/Naxy/Agent-Engineering-Platform/issues/168)。

## M6-E 增量：Spring 租户预算端到端发布冒烟（PR #169，2026-12-15）

- PR #169 已合入 main，合并提交 `4b9dcae5500b2fb1e8867baa9ec2bfc9d629a1c9`。候选 PR head `b82168ff802e4c61acc9a79b6846fab3f5ddb1fc` 的 Python Quality 与 Spring Host Quality 均通过。
- Spring Host Quality 在 Ubuntu / Python 3.11 / Java 17 上从源码构建 wheel，将 wheel 安装到隔离 venv，执行 Maven `verify` 构建 Spring JAR，再运行离线端到端 smoke。受测 PR merge SHA：`e76278123adfe3b2702d75796df213607884bd5c`；JAR SHA-256：`b402b90b7b0519f2bf5e0e096c3544b270708286365c6419029bae74f3fc6e3e`。
- 实际报告：Spring 租户提交 HTTP 202，运行 completed；租户根预算账户版本 3；committed usage 为 1 model request、8 input tokens、5 output tokens、13 cost units；1 个 reservation settled；account 与 reservation verification 均 0 findings；审计使用独立 `BUDGET_READ` 角色。
- Provider 使用离线固定响应及明确 TokenUsage，不调用外部模型 API。该证据覆盖 Spring 认证租户 → 可信队列 → fenced Durable Worker → PersistentBudgetRuntime → Spring 只读审计 API。
- 本项仍为 PARTIAL：不代表 Agent Console 已启用持久化预算；也不替代八项能力在同一个 Release Candidate 上的完整浏览器旅程、全产品安装/升级/回滚及 Windows/Chrome 验收。
- CI：[Python Quality #49428988392](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49428988392)；[Spring Host Quality #49428988338](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49428988338)。
## M6-E 增量：完整安装包与恢复冒烟纳入 CI（PR #170，2026-12-15）

- PR #170 已合入 main，合并提交 `bba2132ab1b1ff70cb89dbb88439a164cc809f5f`。Spring Host Quality 在 PR merge SHA `ee93f1a5de8775a570c86bfddd25bfe903f993a8` 上通过；Python Quality 也通过。
- Spring Host Quality 使用 `actions/checkout` 完整 Git 历史（供固定 M3 回放基线检出），构建 wheel 并安装到隔离 venv，执行 Maven `verify`，然后依次运行 Spring 租户预算 smoke 和 `examples/v1_release_smoke.py`。
- 完整发布 smoke：87 个包文件与源码一致；Agent Console 幂等提交、重启恢复通过；4 个客户端提交 8 条任务全部完成（2.336 秒）；Coding Agent 验证退出码 `[1, 0]` 且最终交付 accepted；SQLite 备份恢复从 pending 到 completed，attempts 1、unresolved operations 0、最终报告持久化、源库未变化。
- 预算端到端数据见前一节 PR #169：1 request、8 input tokens、5 output tokens、13 cost units；1 个 settled reservation；两类 ledger verification 均 0 findings。
- 该 CI 是可复现的安装包/HTTP/运行与恢复冒烟，不是 Chrome UI 验收，也不覆盖 Workflow/Multi-Agent/MCP/Memory-RAG 的完整浏览器操作。V1.0 仍需在同一个候选 SHA 上完成八项能力的统一浏览器旅程、升级和回滚。
- CI：[Spring Host Quality #49429837536](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49429837536)；[Python Quality #49429837569](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49429837569)。
## M6-E 增量：Agent Console wheel 升级与回滚（PR #171，2026-12-15）

- PR #171 已合入 main，合并提交 `4d5177f855fb751b167ca4ae049ad67eb4a1885d`。受测 PR merge SHA `9ca7f53db61f32bd488edf2dc782a382f3c4d153`，基线 SHA `2129e5d4e5fbc5f0552ee22c1662101afe7df467`。
- 两个版本 wheel 分别安装在隔离 venv，共用同一份 SQLite 数据目录。baseline 写入 Agent + 完成运行；candidate 可读并继续写入；回滚到 baseline 后仍可读 baseline 与 candidate 两套 Agent/运行状态。两项断言均为 true。
- Wheel SHA-256：baseline `ca011588db4fad65c76f92ee4c116bae0e29d810ea606d85861227bc9e53f64c`；candidate `f30e621630ab70f71bc06059e93460694d8bc5f39875b9b0d38e046a384b3601`。
- Spring Host Quality 与 Python Quality 均通过。完整链路包括 Maven verify、Spring 预算 E2E、Agent Console/Coding Agent/备份恢复冒烟，以及升级/回滚冒烟。
- 该证据只覆盖 Agent Console 当前 SQLite 持久化数据兼容，不等于 Workflow、Multi-Agent、Memory/RAG、MCP 或未来迁移的全产品回滚验收。八项能力统一 Chrome 浏览器旅程仍待完成。
- CI：[Spring Host Quality #49431671331](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49431671331)；[Python Quality #49431671315](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49431671315)。
## M6-E 增量：真实 Chromium 产品旅程（PR #172，2026-12-15）

- PR #172 已合入 main，合并提交 `dbf7c05eea8b8d8790adff61fdbf0f1532ca9598`；受测 PR head `a3bacf3d5e3015c7618f2485591a5879eea8c22f`。Python Quality 与 Spring Host Quality 均通过。
- 在隔离 wheel 环境中安装 Playwright、MCP SDK 并启动 Chromium `160.0.8195.19`。浏览器直接驱动候选包的 Agent Console，不是静态 HTML 检查。
- 9 项检查通过：Console 加载；注册三个专用 Agent；Knowledge Base 文档保存/搜索；Agent 私有 Memory 保存/搜索；MCP stdio 工具真实执行；Knowledge 绑定 Agent 检索来源；Memory 绑定 Agent 检索私有记忆；两 Agent 依赖 Workflow 成功并显示 Trace；Unified Runs 同时显示 Agent 与 Workflow。
- MCP 使用本地 FastMCP stdio server，provider 使用确定性离线实现。库存工具返回 SKU-42 / available=7；Workflow 下游步骤接收到上游库存结果，并检索到 M6-E Release Policy；Trace API 返回成功。
- Spring 预算 E2E 仍由独立 Spring Host smoke 验证。Agent Console 本身尚未接入持久化预算，因此 Runtime 能力仍为 PARTIAL；不能把 Spring Host 预算证据外推为所有 Console 运行面均有预算控制。
- CI：[Spring Host Quality #49433647657](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49433647657)；[Python Quality #49433647690](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49433647690)。
## M6-E 增量：Agent Console 共享租户预算与完整数据恢复（PR #173，2026-12-15）

- PR #173 已合并至 main，合并提交 `f44ca7ae65585e1fe20aa567ed1587d6eca7061a`；受测 head `21f0889976e34fd269c2bca6f66a4fb74e5287b9`。Python Quality 与 Spring Host Quality 均通过。
- Agent Console 的 `agent-runtime.sqlite` 统一保存 checkpoints、Worker leases、tool execution ledger、Workflow task plans/leases/fences、budget ledger 和 host-owned run identity。每 Agent 版本的队列仍保留独立文件；Workflow definitions/run metadata/Trace 保留在 `workflows.sqlite`。
- 每个 standalone Console data directory 固定一个 host-owned tenant/actor；该 tenant root 由所有 Agent ID、版本和 Workflow step 共享，层级为 tenant→actor→Agent→run。不同 Agent 的 run ID 通过全局 owner registry 防冲突；tenant identity 不能由 prompt、模型输出或 HTTP run payload 指定。
- Agent provider 调用在同一 SQLite 数据库验证 Worker lease；Workflow provider 调用在同一数据库验证 Multi-Agent task lease。预算 reserve/dispatch/settle 每次都重新校验租约；实际 usage 结算，缺失 usage 不伪造扣费并保持 outcome-unknown/fail-closed。
- Real-provider CLI 必须提供 host-owned `--budget-config` 和 `--tenant-id`；Demo mode 明确 unmetered。Tenant budget UI/API 提供策略限额、committed/reserved/remaining、模型请求/Token/成本和只读审计。策略修改通过现有授权管理流程及 expected account version，不允许浏览器直接改策略。
- Legacy Agent checkpoint/Worker lease/tool ledger 与 Workflow task plan/lease 以事务、schema validation、复合主键支持和 portable migration marker 迁入 shared runtime；源文件不删除。回滚导出可把操作状态导回旧 DB，但 pre-budget wheel 只允许离线只读检查，不能执行真实模型调用。
- `console_backup.py` 对 data directory 内全部 `*.sqlite` 使用 SQLite online backup，逐库 `PRAGMA integrity_check`，生成 SHA-256 manifest；恢复只写入新目录。预算策略 JSON、`.env`、MCP credentials 不进入数据备份，需由宿主 secret management 单独保护。
- Browser Chromium journey 使用 deterministic offline provider + local FastMCP stdio server，验证 Agent v1→v2、MCP 工具、Knowledge、Agent Memory、双 Agent 依赖 Workflow、Trace、Unified Runs、预算 UI 和审计；10 次模型请求结算，committed requests=10、reserved requests=0；备份/恢复 8 个 SQLite 数据库后，预算 usage 和 audit event count 保持一致。
- GitHub Actions：[Spring Host Quality #49551602480](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49551602480)、[Python Quality #49551602595](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49551602595)。

## M6-E 增量：预算审计最新事件与 Agent v2 浏览器验收（PR #174，2026-12-15）

- PR #174 已合并至 main，合并提交 `7d2a548060f661b66301425ec58f4a1e504d512b`；受测 head `8aad1b9d17ba3519ba9bb5a9b5d7e1c8e07b35b1`。
- Tenant budget UI 改为显示 append-only event log 中最新 20 条事件；单测校验 event sequence 与最新事件页一致。Chromium 验收显式断言所有模型请求完成后 `reserved.model_requests == 0`。
- 浏览器通过 Agent Console UI 创建 Inventory Agent v2，并使用 v2 执行 MCP 工具调用；跨 Agent Workflow 的第一步也绑定 v2，第二步绑定另一个 Agent v1。预算 root 仍共享。
- Spring Host Quality #49553894732 与 Python Quality #49553894801 均通过；Python 全量测试 `954 passed, 15 skipped`，Ruff 通过。Chromium `160.0.8195.19`：committed model requests=10、input/output tokens=120/80、reserved requests=0；全数据备份/恢复 8 个 SQLite 文件，恢复后 committed requests 和审计事件数一致。
- 此处为 GitHub Actions hosted Ubuntu/Chromium 证据，不代表 Windows 本地复测或生产部署验收。
## M6-E 统一 RC 综合验收与预算感知回滚（PR #175/#176，2026-12-15）

- 统一受测 main SHA：`28e15596498b1abe62a4f2c8a941d348aaa01aa5`。PR #176 已合并；main push 的 [Spring Host Quality #49560181552](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49560181552) 与 [Python Quality #49560181534](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49560181534) 均成功。
- 环境：GitHub-hosted Ubuntu 26.04.1、Python 3.11.18、SQLite 3.46.1、Temurin JDK 17.0.21.1、Maven 3.9.15、Chromium 160.0.8195.19。Python 全量 `954 passed, 15 skipped`，Ruff 通过；10 项 Docker 验证因未配置预加载镜像跳过，5 项 MCP 单测因 Python Quality 环境未安装 optional MCP SDK 跳过。Spring Host job 安装 MCP SDK 并由 Chromium 实际执行 stdio MCP 工具。
- 发布构件：candidate wheel SHA-256 `0730877d15a069ea833fa92a3aaf6e09e92be1bf1b6e8f3176ef8b214c1f3127`；Spring JAR SHA-256 `74e5ca988be4319801a14c649bd384b7a44ed835be7e50d2fb119006115670eb`。Maven `verify` 成功。
- Spring 租户预算 E2E：HTTP 202，运行 completed；tenant budget root version 3；1 request、8 input tokens、5 output tokens、13 cost units；1 reservation settled；account/reservation verification findings 均为 0；审计角色 `BUDGET_READ`。
- 完整发布 smoke：wheel 安装文件匹配 89 项；Agent Console 幂等与重启读回通过；4 个客户端并发提交 8 个运行、8 个完成；Coding Agent replay accepted；备份恢复 pending→completed，attempts=1、unresolved operations=0、source unchanged。
- 预算感知回滚：pre-budget 基线 `dbf7c05` 只执行离线只读导出；budget-aware 基线 `7d2a548` → candidate `28e1559`，baseline/candidate/rollback 的 committed requests 依次为 1/2/3。回滚后仍读取 candidate Agent v2 与两次运行，并成功执行第三次预算请求；同一 tenant account 保持不变，`rollback_continues_enforcing_budget=true`、reserved requests=0、audit events=20。Wheel hashes 与详细报告见 [V1.0 发布冒烟](v1-release-smoke.md)。
- 同一 SHA 的 Chromium 旅程通过 12 项检查：Agent v2、MCP stdio、Memory、Knowledge、依赖 Multi-Agent Workflow、Trace、Unified Runs、预算 UI/审计及预算账本备份恢复。10 次请求结算为 120 input / 80 output tokens、280 cost units、0 reserved；备份覆盖 8 个 SQLite 数据库，恢复后 ledger 与审计事件保持。
- 本轮部署与回滚采用 Jon 指定的本机 Windows 环境，结果记录如下。
### M6-E Windows/Chrome 本地验收（2026-12-16）

- 受测远端 main 为 `0f792161e23bb43e98f404ce52db4a98c13e5901`。相对于 CI 受测产品提交 `28e1559`，差异仅涉及文档。环境为 Windows 10 19045、Python 3.14.10、SQLite 3.50.4、Microsoft OpenJDK 21.0.13.1、Maven 3.9.11、Docker 29.9.3、Playwright 1.66.0 和 MCP SDK 1.30.0。
- 本地构件 SHA-256：已安装 wheel 为 `f9ab8ec35bc54678e9c3685e38b56c3ef2459e1de165bce7c73911f3c96779a3`，Spring JAR 为 `512c49f57ca64048c2f938238ff6f2a0f2d1600558c1e3503b485652f6390944`。
- `mvn -B -f integrations/spring-host/pom.xml verify` 通过 8 项测试。Spring 预算冒烟通过，HTTP 提交为 202，任务完成，结算 1 次模型请求，账本校验发现 0 项问题。
- `v1_release_smoke.py` 通过，覆盖安装包、幂等提交、重启恢复、4 客户端 8 次并发运行、Coding Agent 校验与备份恢复。
- `v1_upgrade_rollback_smoke.py` 通过。pre-budget 版本完成离线只读回退检查；预算感知版本在同一 tenant root 上累计结算 1→2→3 次请求，最终预留 0，回滚后的运行完成。
- `v1_browser_smoke.py` 的 12 项检查通过。Playwright 通过临时启动包装使用本机 Chrome 通道（159.0.8154.58），执行脚本原有断言，覆盖 MCP、Memory、Knowledge、Multi-Agent Workflow、统一 Runs、预算审计及 8 个数据库的备份与恢复。
- 本地预算专项 11 项通过，覆盖租户隔离、预期版本策略更新、损坏账本拒绝和 Console 身份绑定。Workflow 恢复、MCP 与 Console 预算专项 17 项通过。
- `python -m ruff check .` 通过。配齐 JDK 及 `dev,otel,mcp` 依赖后，`python -m pytest -q -rs` 全量 956 项通过、13 项跳过。10 项 Docker 用例未在全量运行中配置镜像，另有 3 项受 Windows 符号链接权限限制。首次基础环境全量运行出现一次 dispatcher 心跳时序失败，原测试在全量复跑中通过（950 通过、19 跳过）。预加载 Alpine 镜像的 Docker 专项首次出现超时与清理确认失败，单独复跑 `tests/test_validation.py` 通过 22 项。
- 矩阵中尚待核对的场景继续由 [Issue #168](https://github.com/Naxy/Agent-Engineering-Platform/issues/168) 跟踪。

### M6-E 本机部署与回滚演练（2026-12-16）

- Jon 指定沿用本机 Windows 环境。演练使用独立临时目录、回环地址、离线模型和测试 SQLite 数据。受测 checkout 为 `89e1f41e3b172f71942b6f53b21fde9eacea71d5`，相对 `0f79216` 仅变更验收文档。
- 使用前次构建的 Spring JAR 和已安装 wheel 启动 Spring Host。预算 HTTP 冒烟通过，提交 202、运行完成、结算一次模型请求，账户和预留校验各发现零项异常。
- 使用新建的三个虚拟环境运行 `v1_upgrade_rollback_smoke.py`，候选 wheel SHA-256 为 `1a160c7896b591795022927705343ae2157ebda8b271427ffc7a0133c198683f`。pre-budget 基线 `dbf7c05` 通过只读回退。预算感知基线 `7d2a548` 回滚后继续读取候选创建的 Agent v2 和运行历史，在同一租户账本完成第三次结算，最终预留为零，保留 20 条审计事件。
