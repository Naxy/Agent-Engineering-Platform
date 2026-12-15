# M6 · V1.0 候选包冒烟验收

从干净的 Git checkout 构建 Python wheel，在独立环境安装后执行本地冒烟。
脚本比对安装包与 checkout 内所有 Python 和 HTML 文件，然后用真实进程和
本地 HTTP 检查两个合并到 main 的入口。

- Agent 控制台注册定义、幂等提交、完成任务。终止并重启控制台进程后，重新读出同一 Agent 和结果。随后用四个并发客户端提交八条任务，逐一核对运行 ID 和输出。
- Coding Agent 在独立 Git 副本运行固定回放，记录首次测试失败和修复后的通过结果。两次计划审批与最终接收均由脚本输入。
- 恢复演练保存已审批待执行的 Coding run。原进程退出后，使用现有 SQLite 备份生成独立快照，并把数据库与相应工作区恢复到新目录。替代进程使用原运行 ID 完成验证和报告提交，脚本核对源库与快照内容未改动。

## 复现

```powershell
$work = Join-Path $env:TEMP ("aep-v1-" + [guid]::NewGuid().ToString("N"))
python -m pip wheel --no-deps --wheel-dir "$work/wheels" .
python -m venv "$work/venv"
$python = "$work/venv/Scripts/python.exe"
$wheel = (Get-ChildItem "$work/wheels" -Filter "*.whl").FullName
& $python -m pip install $wheel
& $python -I examples/v1_release_smoke.py --output "$work/smoke"
```

构建和安装需要预先备好 Python 依赖。冒烟执行使用本地 Demo 提供方，不调用模型服务。
`--output` 使用 checkout 外的新目录。运行需能从本地 Git 历史检出 M3 案例基线。
失败时返回非零退出码，`report.json` 记录候选 commit、失败阶段和诊断，
同目录保留控制台日志、SQLite 数据、Coding Agent JSON Lines 和实际 diff。

本地恢复场景覆盖审批完成、补丁尚未执行的恢复点。并发结果是单机小批次检查。
完整 V1.0 验收还包括生产身份边界、执行中故障、目标负载、产品能力矩阵与目标环境部署。

## 本地证据

实际构建并安装了提交 `1c6c3bc24a0fe096209cc5864d3881a0311f9153`
的 wheel，包元数据版本为 `0.1.0`。本次 wheel 的 SHA-256 为
`794e12e0f0a44cca0dcb7837cb170127a760ee5e209c647c617ba84b05bf967a`。

首轮冒烟验证了 75 个匹配的包文件、控制台幂等提交及重启后查询、
Coding Agent 的退出码序列 `[1, 0]` 和最终验收。
另对临时虚拟环境里的 HTML 做了内容扰动。脚本在启动产品进程之前以
`installed_package` 阶段失败并返回 1，测试后还原了临时文件。

合并后针对 `main` 提交 `d813441f20b6a92f016b629ed902450cef557471`，
控制台、异步派发、Coding Demo 和 Multi-Agent 的相关回归通过 31 项。
候选分支专项测试通过 22 项，Ruff 通过。
候选分支全量 `python -m pytest -q` 通过 854 项，跳过 14 项。
跳过项为 Java 17+ JDK 缺失（1）、未配置预加载的 Docker 校验镜像（10）
和宿主无法创建符号链接（3）。GitHub 没有为 M5 合并提交运行 push 工作流；
候选分支采用本地验收。

### 备份恢复与并发复测

复测提交为 `1cd786628d2c6f1311ad18074df9358426f3dfda`。包源码保持一致，
因此复用原 wheel，并重新比较全部 75 个包文件。四个客户端共提交八条任务，
耗时 2.978 秒，全部完成且输出与对应输入一致。恢复的原运行由
`pending` 进入 `completed`，执行一次，验证通过，最终报告已持久化，
未解决操作数为 0。源库和备份快照的 SHA-256 前后一致。

[复测报告](v1-release-smoke-results.json) 记录实际运行 ID、快照 SHA 和检查结果。

同一提交的备份、Coding Demo、运行处理、运行运维与 Agent 控制台专项通过
19 项，Ruff 通过。使用 JBR 25.0.4.1 和 Maven 3.9.9 执行
`mvn -B -o -f integrations/spring-host/pom.xml verify`，7 项通过。

在随机回环端口启动生成的 Spring Boot JAR，使用隔离数据库和已安装的
Python wheel 作为管道宿主。匿名请求返回 401，认证提交返回 202，
Worker 启动前结果返回 202。带固定模型响应的 Python Worker 执行一次后，
状态和结果均返回 200，内容为 `async queued answer`。

全量复测命令为 `python -m pytest -q`。使用 `AEP_JAVA` 指向 JBR，
并用 `AEP_VALIDATION_DOCKER_IMAGE` 指向本机 Docker 29.9.3 的 Alpine 3.20
镜像 ID `sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc`。
全量通过 865 项，跳过 3 项，均为 Windows 不允许创建符号链接。配置补齐前
同一提交通过 854 项，跳过 14 项。真实 Docker 验收后无 `aep.validation=true` 容器残留。

## M6-E CI 组合验收

Spring Host Quality 在构建候选 wheel 并安装到隔离虚拟环境后，依次执行：

1. `examples/spring_tenant_budget_smoke.py`：真实 Spring HTTP + 租户授权 + Durable Worker + 持久化预算准入/结算 + Spring 只读审计。
2. `examples/v1_release_smoke.py`：安装包文件一致性、Agent Console 幂等提交与进程重启恢复、Coding Agent 固定交付回放、SQLite 备份恢复。

这两项均使用离线固定提供方，不需要模型 API Key。它们与 Maven `verify` 在同一个候选 wheel / Spring JAR 构建 job 中运行。该组合扩大了可重复的发布证据，但仍不替代 Chrome 浏览器的八项产品旅程、目标环境升级/回滚和生产部署验收。
### M6-E GitHub Actions 候选复测（PR #170，2026-12-15）

- PR #170 已合并（`bba2132ab1b1ff70cb89dbb88439a164cc809f5f`）。受测 PR merge SHA：`ee93f1a5de8775a570c86bfddd25bfe903f993a8`；环境 Ubuntu 26.04、Python 3.11.18、SQLite 3.46.1，包元数据版本 `0.1.0`。
- 隔离 wheel 与 checkout 的 87 个 Python/HTML 文件完全一致。
- Agent Console：幂等提交成功；进程重启后同一 Agent 与结果可重开；4 个并发客户端提交 8 条任务，8/8 完成，耗时 2.336 秒。
- Coding Agent：固定回放验证退出码 `[1, 0]`，最终交付状态 `accepted`，基线 commit `29d09e982e7e736648c25b8fad174c5d8e764298`。
- SQLite 备份恢复：原运行从 `pending` 恢复为 `completed`，attempts 为 1，unresolved operations 为 0，最终报告已持久化，源库未变化。
- 同一 Spring Host Quality job 先通过 Spring 租户预算端到端 smoke，再通过本节完整发布冒烟；Python Quality 与 Spring Host Quality 均通过。见 [Spring Host Quality #49429837536](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49429837536) 和 [Python Quality #49429837569](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49429837569)。
- 该证据是安装包、Agent Console HTTP、Coding Agent 和数据库恢复验收，不是 Chrome 浏览器交互验收；Workflow/Multi-Agent/MCP/Memory-RAG 的统一浏览器旅程及全产品升级/回滚仍待完成。
## M6-E wheel 升级与回滚演练

新增 `examples/v1_upgrade_rollback_smoke.py`。脚本以当前候选提交的第一父提交为基线，
从两个 Git 源码树分别构建 baseline/candidate wheel，并安装到两个独立虚拟环境。
两个版本先后启动 Agent Console，但始终共用同一份 checkout 外 SQLite 数据目录：

1. baseline 版本创建 Agent 并完成一条运行。
2. candidate 版本启动后读取 baseline 的 Agent 定义和已完成运行，再创建并完成另一条运行。
3. 关闭 candidate，使用 baseline 版本模拟回滚；确认 baseline 既能读取原始运行，也能读取 candidate 写入的 Agent 定义和运行结果。

报告记录两个 wheel 的 SHA-256、基线和候选 Git SHA，以及升级读取和回滚读取结果。
工作流先完整获取 Git 历史，以便在干净 checkout 中检出第一父提交。该演练覆盖 Agent Console
当前持久化 SQLite 状态兼容，不代表所有产品子系统或未来数据库迁移均已验证；破坏性迁移
和生产回滚仍需独立验收。
### M6-E Agent Console wheel 升级与回滚 CI（PR #171，2026-12-15）

- PR #171 已合入 main（`4d5177f855fb751b167ca4ae049ad67eb4a1885d`）。受测 PR merge SHA：`9ca7f53db61f32bd488edf2dc782a382f3c4d153`；基线 SHA：`2129e5d4e5fbc5f0552ee22c1662101afe7df467`。
- 从基线和候选源码树分别构建 wheel，安装到独立虚拟环境。baseline wheel SHA-256：`ca011588db4fad65c76f92ee4c116bae0e29d810ea606d85861227bc9e53f64c`；candidate wheel SHA-256：`f30e621630ab70f71bc06059e93460694d8bc5f39875b9b0d38e046a384b3601`。
- 共用同一份 checkout 外 SQLite 数据目录：baseline 创建 Agent 和完成运行；candidate 启动后读取 baseline 的 Agent/运行结果并写入新 Agent/运行；再次使用 baseline 版本启动，成功读取 candidate 新写入的 Agent/运行。报告 `candidate_reads_baseline_state=true`、`rollback_reads_candidate_state=true`。
- Spring Host Quality 全链路（Maven verify、预算 E2E、完整 V1 smoke、升级/回滚 smoke）通过；Python Quality 全量测试和 Ruff 通过。此次还启用了 Maven 依赖缓存，并对 Maven Central HTTP 429 加入有限重试。
- 该演练验证 Agent Console 当前 SQLite 持久化数据在两个 wheel 版本间的可读性，不覆盖所有子系统的数据库迁移、未来 schema 变更或生产部署回滚；这些仍需单独验收。
- CI：[Spring Host Quality #49431671331](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49431671331)；[Python Quality #49431671315](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49431671315)。
### M6-E 真实 Chromium 产品旅程（PR #172，2026-12-15）

- PR #172 已合入 main（`dbf7c05eea8b8d8790adff61fdbf0f1532ca9598`）；Python Quality 与 Spring Host Quality 均通过。受测 PR head：`a3bacf3d5e3015c7618f2485591a5879eea8c22f`；Chromium `160.0.8195.19`。
- 在安装后的候选 wheel 上启动 Agent Console，Playwright 驱动真实 headless Chromium 完成 9 项检查：Console 页面加载；注册 3 个专用 Agent；Knowledge Base 文档保存和搜索；Agent 私有 Memory 保存和搜索；通过真实本地 MCP stdio server 执行 `mcp_inventory`；Knowledge 绑定 Agent 检索文档；Memory 绑定 Agent 检索私有记忆；两个专用 Agent 组成有依赖关系的 Workflow 并成功执行；Workflow Trace 渲染；Unified Runs 页面同时显示 Agent 和 Workflow 运行记录。
- Workflow 运行结果包含上游库存步骤输出（SKU-42、available=7）及下游政策检索结果；Trace API 返回成功；Runs UI 显示 Workflow succeeded 和三个 Agent completed。
- Provider 为确定性离线实现，MCP server 为本地 FastMCP stdio 子进程；不需要外部模型 API Key，不调用外部模型。
- 该浏览器旅程覆盖 Agent、MCP、Memory、Knowledge、Multi-Agent Workflow、Trace 和 Unified Runs 的主要用户可见路径。Spring 租户预算仍由独立 Spring E2E smoke 验证；Agent Console 本身尚未接入持久化预算。
- CI：[Spring Host Quality #49433647657](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49433647657)；[Python Quality #49433647690](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49433647690)。
## M6-E Agent Console shared tenant budget, backup/restore, and latest audit (PR #173/#174, 2026-12-15)

- PR #173 merge SHA `f44ca7ae65585e1fe20aa567ed1587d6eca7061a`; PR #174 merge SHA `7d2a548060f661b66301425ec58f4a1e504d512b`. Final tested PR #174 head `8aad1b9d17ba3519ba9bb5a9b5d7e1c8e07b35b1`.
- Spring Host Quality #49553894732 and Python Quality #49553894801 passed. Python Quality: `954 passed, 15 skipped`; Ruff passed. Environment: GitHub Actions hosted Ubuntu, headless Chromium `160.0.8195.19`, deterministic offline provider, local FastMCP stdio server. No external model API was called.
- Agent Console uses one host-configured tenant per data directory. Agent v1 and newly created Agent v2 share the same tenant root; the browser directly ran v2 and bound v2 into the first step of a two-Agent dependent Workflow. The second step used another Agent v1.
- Chromium journey passed Agent registration/versioning, MCP stdio inventory call, Knowledge Base save/search, Agent Memory save/search, Knowledge-bound and Memory-bound retrieval, dependent Multi-Agent Workflow, Trace, and Unified Runs. Tenant budget UI showed 10 committed model requests, 120 input tokens, 80 output tokens, and 0 reserved model requests after completion. The latest 20 append-only audit events are displayed; PR #174 added an explicit test that the UI returns the newest event sequences.
- Full offline data backup/restore covered 8 SQLite databases, including `agent-runtime.sqlite` with budget accounts, reservations, settlements, and audit. Each database passed `PRAGMA integrity_check`; SHA-256 manifest: `dc1ff9d9dbe96f92d5f8fcd420aeb16c58b40a2f7a6fdfdcd2c9e9c52b2b92c0`. Restored Console reported the same committed model-request count and audit event count.
- The upgrade/rollback smoke exports shared Agent and Workflow operational state back to legacy database locations before launching a pre-budget wheel. That downgrade is explicitly offline/read-only; do not dispatch real-provider runs on a wheel that lacks the shared-budget enforcement. The budget ledger remains in `agent-runtime.sqlite`.
- Standalone Agent Console is single-tenant per data directory; multi-tenant service isolation remains on Spring Host + Durable Worker. This CI run is not Windows local revalidation or production deployment approval.