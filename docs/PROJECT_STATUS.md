# Agent Engineering Platform 项目状态

> 唯一动态状态入口。北极星见 [项目章程 V3.0](PROJECT_CHARTER.md)，长期路线见 [总体路线图 V3.0](ROADMAP_V2.md)，当前执行计划见 [V1.2_ROADMAP.md](V1.2_ROADMAP.md)，执行规则见 [项目治理规范](PROJECT_GOVERNANCE.md)。历史记录见 [PROJECT_HISTORY.md](PROJECT_HISTORY.md)。

- 仓库：[Naxy/Agent-Engineering-Platform](https://github.com/Naxy/Agent-Engineering-Platform)
- 最后核对：2026-12-19
- 当前远端 main：`4aaeadd6b0f3735dbc3fbccaaa212a13845dff25`，PR #184 已按 Jon 授权合并，文件树与验收后 HEAD `f89d628` 一致。
- 当前目标：V1.2 / M8 Multi-Agent Engineering（[#185](https://github.com/Naxy/Agent-Engineering-Platform/issues/185)）。M7 已完成本机最终验收和合并，Issue #177、#179 已关闭。M8.1–M8.3 已实现并通过 Windows 本机验收；M8.4 已执行真实模型对照和部分复测，Jon 因额度要求停止调用、提交已有成果，出口仍待完成。

## 当前项目状态（权威快照）

| 工作流 | 状态 | 说明 |
| --- | --- | --- |
| M1 Agent 基础 | 核心已实现 | Provider、Agent Loop、Tool Calling；持续维护 |
| M2 Agent Runtime | 核心已实现 | Queue、Worker、Checkpoint、恢复、预算、Trace、Evaluation；生产验收按 Phase 11 收尾 |
| M3 Workflow / Coding Agent | 已合并 | 真实 Git 仓库闭环，见 [用户指南](m3-coding-workflow.md) 和 [交付报告](m3-delivery.md) |
| M4 Multi-Agent | 首个场景已合并 | 真实交付审查和单 Agent 对照，见 [M4 验收](m4-release-review.md) |
| M5.1 Agent Workspace | 本地验收通过 | 浏览器创建、运行、编辑、历史与重启恢复，见 [本地控制台](m5-agent-console.md) |
| M5.2 Workflow | 已合并，步骤输入缺陷已修复并补充回归测试 | 浏览器运行、依赖阻断、版本历史和真实模型对照，见 [Workflow 指南](m5-2-workflow.md) |
| M5.3 GitHub Workspace Tools | 已合并 | 四项只读 GitHub 工具、仓库白名单、响应边界与凭据脱敏；用户本地 Ruff 与全量 pytest 验收通过，见 [M5.3 指南](m5-3-github-workspace-tools.md) |
| M5.4 Memory + Knowledge Base | 代码已合入；候选分支的实时模型浏览器验收通过 | Memory 由 PR #151 合并；Knowledge Base/RAG 由 PR #149 合并（`10870e7`）。SQLite FTS5、来源检索、显式工具绑定、共享 Workspace 数据库、管理页面与 HTTP API 已进入 main。Windows 本地验收记录：56 项专项通过、Ruff 通过、全量 913 项通过、14 项因环境限制跳过。M6 候选分支已通过实时模型浏览器联调。见 [Memory 指南](m5-4-agent-memory.md) 与 [Knowledge Base 指南](m5-4-agent-knowledge-base.md) |
| M6 / V1.0 产品基线 | 已完成（用户确认目标环境验收） | #169–#176 已合并，统一 RC `28e1559` 已通过 CI；Windows/Chrome 与本机部署回滚已完成，M6 总验收和 #168 已关闭。证据见 [M6 验收记录](m6-product-acceptance.md)。 |
| M7 / V1.1 Coding Agent | 已验收并合并 | PR #184 合并到 `4aaeadd`；最终 Windows 验收代码 `98beab2`，994 项全量通过，额外 5 项 MCP 专项通过，Chrome 14 项通过。 |
| M8 / V1.2 Multi-Agent Engineering | M8.1–M8.3 本机验收通过；M8.4 暂停 | [#185](https://github.com/Naxy/Agent-Engineering-Platform/issues/185)，复用现有 DAG、角色执行、Workflow 和 M7 审批边界。 |


## M8.1 结构化角色交接（2026-12-19）

- 基线 main `4aaeadd`、受测代码 `0f713f277566d5ace498a9a5e885fb60eb9c3db0`。宿主 `ModelRoleAgent.result_fields` 支持可选的 1–16 个 JSON 文本字段，随注册计划绑定；更换契约时原执行拒绝恢复，原有无契约角色及执行 ID 保持兼容。Workflow 的 Agent 版本和步骤快照保存交接契约，认证保存入口及浏览器支持配置，已有自由文本工作流保持原行为。
- 合法 JSON 交接按确定性规范化保存，拒绝重复、缺失、多余、类型错误、空值及非法输出。失败仅阻断相关依赖链；独立角色仍可完成。历史、Trace 和预算继续复用现有协调器；不引入额外 Runtime 或工具权限。
- Windows 10 19045 / Python 3.14.10 / SQLite 3.50.4 / Chrome 159.0.8154.58 / Playwright 1.66.1 / MCP 1.30.0。专项 Multi-Agent、Host、Trace、Workflow、恢复 39 passed，Ruff 与差异检查通过。安装并补齐 MCP、OpenTelemetry 测试依赖后，JBR 25.0.4.1 的常规全量 998 passed / 13 skipped / 0 failed（262.06 s）；跳过为预加载镜像未配置 10 项及符号链接权限 3 项。真实 Docker 29.9.3 + Alpine 3.20 的全量 1007 passed / 3 skipped / 1 failed，既有容器创建超时用例独立复测 1.93 s 通过，无残留容器；未改动容器实现。
- 独立安装 wheel SHA-256 `3b7b116c399ea642fa58a909614162968f718aa18ea867d4f5b64fad214938ad` 后执行 `-I examples/v1_browser_smoke.py --browser-channel chrome --output <output>`，报告 `status=passed`、15 项检查通过。合法结构化交接传给后继 Agent，非法输出导致第一步失败、第二步明确 blocked，历史重开显示原契约和结果；M7 两条交付旅程仍通过，9 库备份恢复、20 次已结算模型请求、0 预留。报告 SHA-256 `c040fc6434f666f7574fabfcb475079046631529e3ea52a9d6163a52d7b60344`。使用确定性离线 Provider，不主张已获得实时模型质量优势。
- M8.1 功能切片已完成本机验收；M8.2、M8.3、M8.4 尚待完成，整体 M8 仍在进行中。

## M8.2 任务分解、工程角色与 Coding Agent 交接（2026-12-19）

- 代码 `01e961d762af392303233696c012c186745eba9a`：Workflow 支持可版本化 Planner/Engineer/Tester/Reviewer 角色、独立步骤指令和验收标准。只有已成功运行的终点 Reviewer 结构化结果才可由操作者显式创建新 Coding Agent 计划。取自只读已提交结果并绑定 Workflow ID、运行、版本、步骤、Agent 版本和证据 SHA-256；模型接收不可信证据，既有仓库、验证命令和写入白名单不变，创建后等待 M7 人工审批。认证 API 测试证明伪造来源、缺参数和未认证调用被拒绝，代码未被改写。
- 集成代码 `6b9593c12ee653e9e00bdf067ddad244aab6684c`：自然语言生成可编辑 DAG 草案；限定用户选定 Agent 版本和角色，校验唯一任务、依赖、终点 Reviewer、验收标准等；拒绝模型工具调用、越权角色、断开依赖和无效 JSON。生成不执行或保存，须用户保存并启动。复用现有预算和 Trace。
- Windows 专项 34 项通过，自动计划专项 12 项通过。全量分别 1000 passed / 13 skipped 和 1007 passed / 13 skipped（271.55 s）；Ruff、差异检查通过。安装 wheel 的 Chrome 16 项与 17 项检查全部通过；最终 M8.2 wheel SHA-256 `e8e133a59bbf53cf8bcdafe934337811eb7d90d7252cedd6b37aa4aa5da07043`，浏览器报告 SHA-256 `171084630e1e64df22d539614c738dbb0e522b9adb56c1d31d8532b0392979f5`，记录三角色草案生成、审批、持久化 Reviewer 交接及旧 M7 旅程。确定性离线 Provider。

## M8.3 冲突阻断与接管（2026-12-19）

- 代码 `f0e2ec6e9428c688329ac9ebb74824e293d57276`。Reviewer 结构化结果增加 verdict/conflicts 字段，只有明确 ready 且 conflicts=none 的已提交终点审查才可创建 Coding Agent 计划。未解决分歧、矛盾的输入、缺失或不合法的审查结论阻断交接；保留已完成步骤、冲突证据和历史。旧无 verdict 的 Reviewer 历史仍可读，需重新评审后再交接。租约过期重启接管复用已提交结构化交接，测试验证旧 fencing token 无法覆盖结果。
- Windows 专项 35 项通过，最终常规全量 pytest 1012 passed / 13 skipped / 0 failed（276.83 s），Ruff 通过。跳过为未配置真实 Docker 10 项及 Windows 符号链接 3 项，M8.1 已独立验证 Docker。候选 wheel SHA-256 `ec0f3e4822a27b4d594bd539db0c22b82df5254f02a82e188c0adcde01e7786a`，Chrome 18 项检查全部通过，包括真实 UI 冲突阻断与正常交接；报告 SHA-256 `66761d5d6c00b72ccdfd55716c2428fc78d4c2bbaf72267bdac2a9f3e59f14b0`。M8.4 尚需实际模型与单 Agent 对照，整体阶段未退出。

## M8.4 实时模型对照与暂停交接（2026-12-19）

- Jon 已授权限量实时模型对照，使用本机配置的 `qwen3.7-flash`，两项实际代码任务在隔离 clone 中以同一 Git base `f0e2ec6`、相同目标与写入范围、宿主验证和独立 oracle 对照。任务为 Summary Evaluation 的非空标记校验与 Tool Arguments 的递归 JSON 类型／有限数值校验。验收脚本 [m8_real_repository_comparison.py](../examples/m8_real_repository_comparison.py) 支持同一 base 的限额单任务、单路径复测。
- 第一轮 12 次模型请求，报告显示两条单 Agent 路径均修改了两个批准文件，首次验证及一次修复后的验证未通过。两条多角色路径均因 Planner 输出不是有效 JSON 被安全阻断，未创建 Coding Agent 任务。第一轮实际用量 23,518 input / 67,660 output tokens；单价未配置。原始报告：本机临时目录 `aep-m8-live-comparison-20261219-202356/report.json`。
- 已修复实际模型发现的交接提示缺口：`460363e` 将宿主 JSON 输出契约同时绑定到系统指令，明确禁止 Markdown 围栏或附加文字，模型内容仍由严格解析器验证。专项 34 项通过；后续完整代码本机全量 1012 passed / 13 skipped / 0 failed（278.84 s）；Ruff 通过；独立 wheel SHA-256 `2be6ac3fc84f20ce95985bef5016cc58ac265d98335dc8d001af66d63da78388`，Chrome 18 项通过，报告 SHA-256 `7a2c733c682f5fad57e8ed7d9670b163d269fda1204f8a2c1f9e57e4c4747f88`。
- 使用修复后的宿主与原始相同 base 分别复测两条多角色路径。Summary Markers 的 Planner、Engineer、Reviewer 三步均完成并通过结构化交接，Reviewer 返回 needs_rework，阻断后续改写，3 次请求、2,645 input / 6,715 output tokens。Strict Tool JSON 的三角色全部完成，Reviewer 返回 ready，已生成并批准隔离的 Coding Agent 计划；第一个补丁已应用，第二个补丁生成中。Jon 要求因额度立即停止，已终止实时模型进程；该路径未完成验证和交付。第一轮与完整复测报告共记录 15 次、26,163 input / 74,375 output tokens；被中止的最后路径额外至少 5 次已返回、1 次生成处于 STARTED，完整 token 和最终结算尚不明。
- 本地证据目录 `aep-m8-retry-summary-markers-20261219-203527` 与 `aep-m8-retry-strict-tool-json-20261219-203648`。源工作区及远端 main 未修改实验任务；实验 checkout 与 SQLite 保留便于恢复审查。当前没有两项成功的真实任务交付，也未证明整体质量收益；M8 出口仍待真实模型对照、验收及 Jon 合并授权。暂不发起更多模型调用。

## M7.4 统一交付体验（2026-12-19，代码与 CI 验收完成）

- 历史开发 PR：[PR #184](https://github.com/Naxy/Agent-Engineering-Platform/pull/184)。最新受测代码 head：`600f8823638a39bc028d90abd6f729aa22be998d`；main 仍为 `7d7287f`，未合并、未部署。
- Unified Runs 增加结构化 Coding Agent Delivery Report：仓库、分支、Base SHA、Plan fingerprint、变更文件、验证结果、有限修复次数、补丁 diff、证据 Review、人工 disposition 和 run-scoped budget committed/reserved 用量及 USD 成本。
- 修复只读历史投影在人工作出 accepted / rejected / rework_requested 后丢失执行报告的问题。历史投影保留原有 count-only 隐私约束，不返回文件路径、模型输出或 stdout/stderr；同时保留人工决定。
- 自动化真实仓库浏览器验收（Windows Chrome）：在 Agent Engineering Platform 的隔离 clone 中完成两个不同 Base SHA 的独立任务。第一项为双文件修改，首次验证失败，单次 bounded repair 应用 2 个已批准补丁，二次验证通过并人工接受；第二项在新基线修改独立 README 文件，无需 repair，历史可重新打开并人工接受。原始 checkout/main 未被修改。
- Windows Chrome 两次任务 Base SHA：`f33244b38a52f2c4d45e6c4727dcdf64810bba7c`、`da58d98cf49a16f8973e1434e8e586f41489aa7b`。两次 disposition 均为 `accepted`。
- 最新 head 三条 CI 全部成功：Python Quality `980 passed, 15 skipped`，Ruff `All checks passed`；Spring Host Quality 8 项测试通过、Maven `BUILD SUCCESS`，预算/安装包/备份恢复/升级回滚/Chromium 产品旅程通过；Windows Coding Agent Acceptance 两任务浏览器旅程通过。
- 新增历史报告隐私回归、预算摘要及 UI 交付报告断言；曾发现并修复历史报告测试的 import-order lint 问题，最终 head 三项工作流均为 success。
- M7 自动化验收已覆盖两个独立真实仓库任务；本机复测与最终出口审查证据见下节。Jon 已授权验收通过后合并。M8 不提前并行启动。

## M7 Windows 目标环境复测（2026-12-19）

- 在 Jon 的本机 Windows 10 Pro 22H2（19045）独立 worktree 中测试 PR #184 HEAD `098783827dd90224ed1d331b79a05fe879c1261b`，与 CI 受测 `600f882` 的差异仅为两份文档。远端 main `7d7287f`；原工作区及 stash 保留。Python 3.14.10、SQLite 3.50.4、Git 2.56.1、Ruff 0.17.6、Docker 29.9.3、Chrome 159.0.8154.58、Playwright 1.66.1、MCP 1.30.0。
- `python -m pytest -q -ra` 为 976 passed / 19 skipped / 0 failed（248.28 s）；Ruff 及 `git diff --check` 通过。跳过项为未配置 Java 1 项、预加载 Alpine 10 项、源环境未安装 MCP 5 项及 Windows 符号链接权限 3 项。另配置本机 JBR 25.0.4.1 和 Alpine 3.20 镜像 ID `sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc` 复测 Java/Docker。初次并行测试出现两个失败（短租约崩溃恢复、Docker 清理超时），单独重测两项均通过；随后串行执行 Coding Console/History/Run Handler/Patch Executor/Host/Validation Executor、Java Pipe 与 Validation 专项，72 passed / 0 skipped / 0 failed（96.47 s）。
- `python -m pip wheel --no-deps --wheel-dir <wheels> .` 构建 wheel（SHA-256 `842df1fd8a10d9a3f10c5ebbda21269b1a4a8063aefd41f6d6ac3854ddcbd858`），在独立 venv 安装候选 wheel、Playwright 和 MCP，并执行 `<venv>/Scripts/python.exe -I examples/v1_browser_smoke.py --browser-channel chrome --output <output>`。报告 `status=passed`，14 项检查全部通过，报告 SHA-256 `c4539f836672ed3625b9d64f0c19455a7cae3c51e55523fc3558e6b873c75ca0`。使用确定性离线 Provider、真实 Windows Chrome、本机 Console/Worker/SQLite 和隔离的项目仓库 clone。
- 第一项运行 `d2f14b0750d546158484ac42329a44b1`，base `fd9de089c11e3e46ecb0d78bfa6999f092f65efd`，修改两个已批准夹具文件，验证退出码 1→0，单次修复中应用两个补丁；第二项运行 `9a57f81bc3ff4d90bd56f373ec6a3a5b`，base `65068207d0cc20ba4e1bfa45bc3886bf98eb7c2c`，修改独立 README，首次验证通过。两个运行均由浏览器脚本提交 accepted 决定并持久化，预算提交分别为 5 和 2 次模型请求，reserved 都为 0。9 库备份恢复通过，累计 18 次模型请求、20 条审计事件。
- 本机技术复测与 CI 证据已具备。Jon 随后查看演示并授权最终验收通过后合并；本轮审查结果见下节。

## M7 最终出口审查（2026-12-19）

- 最终受测代码 `98beab22fcfca4f78674efa12cadafc504ae8699`，以 `7d7287f` 为共同 main 基线。检查 PR 增量、鉴权和仓库绑定、审批／校验策略指纹、操作日志和租约、预算与取消、报告隐私及验收决定。
- P1 修复：Unified Runs 报告计数取自完整任务和变更列表，保留只读历史 count-only 兼容；常规启动入口开放宿主 retry-safe 标记与 0–2 修复上限，限制变化要求重新提交审批；恢复遇已持久化的修复阶段转入 `needs_review`，避免重复消耗修复次数或改写文件；缺失或阻断的 Review 证据禁止新接受决定。普通补丁恢复及只读旧报告行为保留。中断的已开始修复需人工审查工作区和日志，作为本机恢复边界。
- Windows 10 Pro 19045、Python 3.14.10、SQLite 3.50.4、JBR 25.0.4.1、Docker 29.9.3、已加载 Alpine 3.20、Ruff 0.17.6。最终 `python -m pytest -q -ra` 994 passed / 8 skipped / 0 failed（290.26 s），包含真实 Java/Docker；首次全量出现 1 项 Docker 校验超时，独立重测通过，完整复测通过。5 项 MCP 跳过在安装 MCP 1.30.0 的候选 wheel venv 专项复测均通过；余 3 项为 Windows 符号链接权限。Ruff 与 `git diff --check` 通过，无遗留验证容器。
- 最终 wheel SHA-256 `68a59a110136ef30795ae878ad580c3eb5847c5619f542106c65bee355710f10`；Chrome 159.0.8154.58 / Playwright 1.66.1，独立安装后 `-I examples/v1_browser_smoke.py --browser-channel chrome --output <output>` 14 项全部通过。两次运行 `a83effb4d1634cb99c946d7968c91f29`、`14cc727c2ead4acd82ded530fd920566`，分别为 2/2 和 1/1 任务/文件，修复次数为 1 和 0；浏览器断言实际摘要计数、accepted、预算、补丁和验证证据，reserved 均为 0。报告 SHA-256 `42e09be147819b573e61a9b20b008adbe06e6eae848e635c27c94a360160009a`。离线确定性 Provider，隔离真实仓库 clone，不涉及真实业务仓库改写。
- 审查发现的 M7 阻断问题已修复并完成本机复测；本次是 Codex 出口审查，GitHub 上无独立审查提交或未解决线程。旧 CI SHA `600f882` 与本轮本机结果分别记录，本轮未触发远程 Actions。Jon 已明确授权在最终验收和审查通过后合并 PR #184，并正式进入 M8。

## M7.1 Windows/Chrome 本地验收（2026-12-16）

- 受测提交 `7a33343bf6f3bed1a504f5581580f89b2fd82542`。Windows 10 22H2（19045），Python 3.14.10、SQLite 3.50.4、Git 2.56.1、Ruff 0.17.6、Chrome 159.0.8154.58、Playwright 1.66.0 和 Docker CLI 29.9.3。
- 将 `PYTHONPATH` 指向 checkout 的 `agent_python/src` 后，`python -m pytest -q tests/test_coding_console.py -ra` 为 6 项通过，涵盖持久化任务、脏 checkout、基线变更、认证、拒绝及审批互斥。`python -m ruff check .` 通过。`python -m pytest -q -ra` 为 956 项通过、19 项跳过（无 Java 17+ JDK 1 项，未配置预加载 Alpine 10 项，源代码测试环境缺少 MCP 5 项，平台禁止创建符号链接 3 项）。
- 使用 `python -m pip wheel --no-deps --wheel-dir <wheels> .` 构建候选包，在独立 venv 安装 wheel、Playwright 和 MCP 后执行 `<venv>/Scripts/python.exe -I examples/v1_browser_smoke.py --browser-channel chrome --output <output>`。脚本在 loopback 随机端口启动 Console 和 Worker。13 项浏览器检查通过，覆盖任务创建、审批、修改 `src/app.py`、宿主验证、统一运行历史、Trace、共享预算及 9 个数据库备份恢复。使用确定性离线 Provider；安装环境的 MCP 浏览器旅程通过。wheel SHA-256 为 `b1470fb18547413fa10e1334469b04361da675631f0f81f643f8bc57bcddf28f`。
## M7.2 计划、审批与受限执行（本地验收通过）

- [Draft PR #181](https://github.com/Naxy/Agent-Engineering-Platform/pull/181) 以 M7.1 分支为基线，首个切片代码 `64adb55`。Runs 展示任务依赖与验收标准。审批与 Worker 复核 checkout 身份及宿主策略，覆盖写入白名单和验证命令。首次执行要求干净 checkout。旧待审批任务需重新提交，历史仍可查。
- Windows 专项测试 131 项通过、2 项因 Java 或 Docker 镜像配置跳过。全量 pytest 959 项通过、19 项跳过，原因同 M7.1。Ruff 通过。使用与 M7.1 相同的 wheel 与 Chrome 命令在独立 venv 中复测，13 项检查通过。双文件修改按任务依赖顺序完成，宿主验证退出码为 0，备份恢复后累计 13 次模型请求，预留为 0。wheel SHA-256 为 `e1dedd9060029d2e5064b95fd6948cb60cfe3d2e8def0ca1dd022e9efc8827d7`。
- 第二个切片产品代码 `4f03436`。Unified Runs 和认证 API 支持取消已审批的执行。排队任务立即取消，执行中任务在下一执行边界停止。已开始的调用可结束，已写入的变更保留审阅。复用 SQLite 队列干预记录，重开后仍可查看取消状态。
- 在文件已写入、补丁成功日志尚未提交时终止 Console Worker 进程。重开相同数据库与 checkout 后复用原审批，核对已写文件，仅保留一条恢复后的应用记录并完成宿主验证。队列先于 Worker 租约到期时，等待旧租约释放可退还本次尝试。执行 `python -m pytest -q tests/test_coding_run_patch_executor.py tests/test_coding_console.py -ra`，17 项通过。
- Coding Agent、durable 与队列专项 155 项通过、2 项跳过。全量 `python -m pytest -q -ra` 为 961 项通过、19 项跳过，原因同 M7.1。Ruff 通过。
- Windows 10（19045）、Python 3.14.10、SQLite 3.50.4、Chrome 159.0.8154.58。本阶段沿用 M7.1 的隔离 wheel 与 `-I examples/v1_browser_smoke.py --browser-channel chrome --output <output>` 命令。14 项检查通过，新增浏览器排队取消及 Trace。候选 wheel 的程序代码与 `4f03436` 一致，打包后补充了 README。wheel SHA-256 为 `e698749e57c85a3ee18baaf5fa3609a53d6c3a4d4a6b7cf4a8f2e59de94e01c8`。
- 真实仓库验证使用 Agent Engineering Platform `61eb5a8` 的一次性 clone，通过 Chrome 提交并审批具有依赖关系的双文件文档任务。运行 `7fd157078f46420b9ceb6ccbdccfabee` 只修改 `docs/phase-11/architecture.md` 与 `docs/phase-11/operations/README.md`。宿主校验了目标文本、实际变更路径及 `git diff --check`，退出码为 0。两次浏览器验收均使用确定性离线 Provider。

## M7.3 验证驱动修复与人工交付审查（PR #184，CI 通过）

- 历史实现：[PR #184](https://github.com/Naxy/Agent-Engineering-Platform/pull/184)，核心实现 head `4136bf2d2584cd94ad831d9558380623f2413632`；最新受测代码 head `04e9c4bb0fb43bec3a191a0fb94de3ebab64b011`。
- 最新 head `04e9c4b` 的三个工作流全部成功（2026-12-17）：Python Quality 为 978 passed / 15 skipped，Ruff 全部通过；Spring Host Quality 为 8 项测试通过、BUILD SUCCESS，安装包/预算/备份恢复/Chromium 旅程均通过；Windows Coding Agent Acceptance 通过。Windows 浏览器旅程使用当前 Agent Engineering Platform checkout 的隔离克隆，并在其中新增已跟踪的测试夹具文件；报告确认首次验证 exit code 1，单次 bounded repair 应用 2 个已批准补丁，第二次验证 exit code 0，证据 verdict 为 `ready_for_human_acceptance`，随后 UI 人工决定 `accepted` 已持久化。此前浏览器夹具的换行转义和路径断言问题均已定位修复，当前 head 复验通过。Console host 配置已正式暴露 `validation_retry_safe` 与 `max_repair_attempts`（0–2，默认 1），并增加边界/传递测试。
- 有界自动修复：仅当所有已批准验证 profile 明确标记 `retry_safe` 时才允许；默认 1 次、host 可配置 0–2 次且硬上限为 2。模型仅接收原始验收标准、已批准路径的当前文件快照和结构化失败元数据，不接收任意 stdout/stderr；不允许扩大路径、命令、工具或权限。
- 每次生成、补丁应用和重跑验证使用独立持久化操作记录；沿用原审批范围、租户预算、lease fencing、取消和 workspace mutation lock。最终报告保留每次修复的 diff 与验证证据；不宣称自动回滚。
- 人工交付决定：追加式 HUMAN_REVIEW 记录 actor、decision、timestamp、evidence verdict 和 reviewer comment；支持 accepted / rejected / rework_requested。确定性证据审查存在阻断项时禁止 accepted；相同决定幂等，冲突决定拒绝。结果通过 Host、JSON adapter、认证 Console API 和 Unified Runs UI 暴露。
- 已新增自动化测试覆盖：验证失败触发一次受限修复并通过、非 retry-safe 不自动修复、逐次 diff 与验证操作留痕、人工接受/拒绝/返工、幂等/冲突、重启读取、API 权限和 Console token 保护。
- 当前剩余工作不是 CI 修复：需完成真实仓库场景验收，确认修复仅在批准范围内、失败证据可审查、人工接受/拒绝/返工在浏览器流程中闭环，并记录受测 SHA、环境和限制。未经 Jon 授权不合并 main、不部署。


## Phase 11 当前状态

- 11.0：已合并。
- 11.1-A 至 11.1-F：已合并；11.1-F 生命周期审计显式排序字段、VACUUM 和数据库重开测试仍列为待核查技术债，需先核对当前 main 是否已解决。
- 11.2：已合并。
- 11.3-A：已合并（PR #128）。
- 11.3-B：已合并（PR #129，main 合并提交 `0240c263`）。
- 11.3-C：C1 已通过 PR #130 合并。C2 已通过 PR #132 合并，C3/C4 暂停。
- 11.3-D/E、11.4、11.5：按 V2.1 产品优先决策暂停。仅 P0 问题可打断产品开发。

## 当前活动 PR 与下一步

- [PR #184](https://github.com/Naxy/Agent-Engineering-Platform/pull/184) 已合并（`4aaeadd`）；实际远端 main 文件树与已验收的 PR Head `f89d628` 相同。
- [Issue #185](https://github.com/Naxy/Agent-Engineering-Platform/issues/185) / [Draft PR #186](https://github.com/Naxy/Agent-Engineering-Platform/pull/186)：M8.1–M8.3 本机验收通过，M8.4 实时模型对照因额度暂停，结果未达到阶段出口要求。
- [PR #183](https://github.com/Naxy/Agent-Engineering-Platform/pull/183)：已关闭（superseded by #184）；#184 分支包含其完整提交历史与代码，避免重复合并。
- [Issue #177](https://github.com/Naxy/Agent-Engineering-Platform/issues/177)：M7 总任务已关闭。
- [Issue #179](https://github.com/Naxy/Agent-Engineering-Platform/issues/179)：M7.1 已关闭。
- [PR #180](https://github.com/Naxy/Agent-Engineering-Platform/pull/180) 已合入 main（`61eb5a8`）；[PR #178](https://github.com/Naxy/Agent-Engineering-Platform/pull/178) 已合入 main（`7d7287f`），确立 V3.0 战略基线。
- M6-E #169–#176 已合并；V1.0 / M6 目标环境验收已由 Jon 确认完成，历史证据见 [M6 验收记录](m6-product-acceptance.md)。


- [PR #134：M3 Workflow / Coding Agent](https://github.com/Naxy/Agent-Engineering-Platform/pull/134) 已合并，提交为 `ffa5d8b`。
- [PR #135：M4 多角色交付审查](https://github.com/Naxy/Agent-Engineering-Platform/pull/135) 已合入 main，合并提交为 `1711b3f`。
- [PR #136：M5 本地 Agent 控制台](https://github.com/Naxy/Agent-Engineering-Platform/pull/136) 已合入 main，合并提交为 `d813441`。
- [PR #137：M6 候选包冒烟验收](https://github.com/Naxy/Agent-Engineering-Platform/pull/137) 已合入 main，合并提交为 `df245bd`。
- [PR #138：M6 本地集成候选](https://github.com/Naxy/Agent-Engineering-Platform/pull/138) 已合入 main，包含取消场景和本地负载基线。
- [Issue #142：M5.1 Agent Workspace](https://github.com/Naxy/Agent-Engineering-Platform/issues/142) 已通过本地验收。[PR #143](https://github.com/Naxy/Agent-Engineering-Platform/pull/143) 记录产品优先路线，保持独立。
- [PR #144：M5.1 Agent Workspace](https://github.com/Naxy/Agent-Engineering-Platform/pull/144) 已合入 main，合并提交 `9927ebc`。
- [PR #145：M5.2 浏览器 Workflow](https://github.com/Naxy/Agent-Engineering-Platform/pull/145) 已合入 main，合并提交 `44f197d`；补充步骤级任务输入回归测试的代码已提交，但该新增测试尚未在本环境执行。
- [Issue #146：M5.3 GitHub 只读工具](https://github.com/Naxy/Agent-Engineering-Platform/issues/146) 已完成，PR #147 已合并，提交 `2e272c2`。用户本地验证：`python -m ruff check .` 通过；`python -m pytest -q`：887 passed, 11 skipped in 147.89s。
- [PR #130：Phase 11.3-C1](https://github.com/Naxy/Agent-Engineering-Platform/pull/130) 已合入 main，合并提交为 `29d09e9`。
- [PR #131：治理 V2.0](https://github.com/Naxy/Agent-Engineering-Platform/pull/131) 已于北京时间 2026-12-09 21:53 合入远端 main。
- [PR #132：Phase 11.3-C2](https://github.com/Naxy/Agent-Engineering-Platform/pull/132) 已解除冻结并合入 main，合并提交为 `40ff61c`。
- [PR #133](https://github.com/Naxy/Agent-Engineering-Platform/pull/133) 已合入 main，合并提交为 `e0c8ed4`。

- [Issue #150：M5.4 Agent Memory](https://github.com/Naxy/Agent-Engineering-Platform/issues/150) 已由 [PR #151](https://github.com/Naxy/Agent-Engineering-Platform/pull/151) 合入 main，合并提交 `cd516618`。实现已进入主干；测试尚未获得执行证据。
- [PR #149：M5.4 Agent Knowledge Base / RAG](https://github.com/Naxy/Agent-Engineering-Platform/pull/149) 已合并，合并提交 `10870e7`。包含 SQLite FTS5 知识库、来源检索工具、浏览器管理页面、API 和共享 Workspace 存储。
- [Issue #152：M6 V1.0 产品验收](https://github.com/Naxy/Agent-Engineering-Platform/issues/152) 持续跟踪八项能力验收。 [PR #153](https://github.com/Naxy/Agent-Engineering-Platform/pull/153) 已合并（`7e0c929`）：三个控制台导航统一，Knowledge Base 保存刷新问题修复；候选代码通过 Chrome 实时模型 Memory/RAG 联调和本机 wheel 升级回滚演练，见 [M6 验收记录](m6-product-acceptance.md)。[PR #154](https://github.com/Naxy/Agent-Engineering-Platform/pull/154) 已合入 main（`b1d88d9`），实现 Agent 与 Workflow 统一运行历史，并新增 Workflow Trace 持久化、只读查询 API 和运行详情轨迹面板；Windows 本地专项、Ruff、全量 pytest 和 Chrome 统一运行历史验收已通过，见 [M6 验收记录](m6-product-acceptance.md)。
- [PR #155](https://github.com/Naxy/Agent-Engineering-Platform/pull/155) 已合入 main（`718628e`），将默认 Actions 令牌权限设为 `contents: read`，并增加手动触发。
- [PR #159](https://github.com/Naxy/Agent-Engineering-Platform/pull/159) 已合并（`b67b97f`）：本地 stdio MCP 工具注册、Agent 显式绑定、Workflow 复用 Agent 版本和受限错误处理；安全文档明确子进程继承控制台 OS 权限，不构成沙箱。
- [PR #162–#167](https://github.com/Naxy/Agent-Engineering-Platform/issues/160) 已完成 M6-D：Workflow 五类进程崩溃边界恢复；Durable Worker 同库租户预算、fenced admission/settlement；Spring 租户只读审计 API；版本化预算策略变更 CLI。PR #167 合并提交 `4989e4a`，Python Quality 与 Spring Host Quality 均通过。
- [Issue #160](https://github.com/Naxy/Agent-Engineering-Platform/issues/160) 已关闭。M6-E [PR #169](https://github.com/Naxy/Agent-Engineering-Platform/pull/169)–[PR #172](https://github.com/Naxy/Agent-Engineering-Platform/pull/172) 建立 Spring 预算 E2E、安装/恢复、wheel 升级回滚和 Chromium 旅程；[PR #173](https://github.com/Naxy/Agent-Engineering-Platform/pull/173)（`f44ca7a`）实现 Agent Console 共享租户预算、同库 Worker/Workflow lease fencing、预算 UI、完整 SQLite 备份恢复与只读降级导出；[PR #174](https://github.com/Naxy/Agent-Engineering-Platform/pull/174)（`7d2a548`）补齐最近审计事件和 Agent v2 浏览器验收；[PR #175](https://github.com/Naxy/Agent-Engineering-Platform/pull/175) 记录 RC 构建环境/构件指纹；[PR #176](https://github.com/Naxy/Agent-Engineering-Platform/pull/176)（`28e1559`）补齐真实 budget-aware release rollback：1→2→3 requests、同一 tenant root、回滚后继续 enforcement。统一 RC 证据见 [M6 验收记录](m6-product-acceptance.md)、[预算运行手册](agent-console-budget.md) 与 [V1.0 发布冒烟](v1-release-smoke.md)。[Issue #168](https://github.com/Naxy/Agent-Engineering-Platform/issues/168) 仍待 Windows/Chrome 与目标部署验收。
- PR #149 本地验收覆盖最终提交 `e3939bf`。Windows 10、Python 3.14.10、SQLite 3.50.4、Docker CLI 29.9.3。知识库、控制台、工具绑定、GitHub 只读工具及 Memory Store 专项测试 56 项通过，`python -m ruff check .` 通过，`python -m pytest -q` 全量 913 项通过、14 项跳过。跳过原因包括 Java 17+ JDK 不可用（1 项）、未配置预加载的 Alpine 镜像（10 项）及当前环境不允许创建符号链接（3 项）。HTTP/API 与页面集成测试已通过。M6 候选分支已补齐真实浏览器链路证据，实时模型复测已通过。

## 已知项目约束

- GitHub Actions 的 M5.1、M5.2 合并提交及 M5.3 PR 分别触发 Run `49082164431`、`49082221348`、`49083215377`，均显示 failure，但对应 job 没有可见执行步骤且日志不可用；根因未确认，不能将其解释为测试失败或通过。需要本地验收并记录 OS、Python、Java/Maven、Docker、SQLite、命令、跳过原因和受测 SHA。
- 当前 SQLite/Worker 方案以单机或单主机可靠执行为边界，不宣称多主机分布式调度。
- 合并 main、生产部署、破坏性操作、重大架构/安全范围变更仍需 Jon 明确授权。
- P2 未来扩展进入技术债，不自动插入当前阶段。

## 正式技术债台账

| ID | 项目 | 级别 | 处理方式 |
| --- | --- | --- | --- |
| TD-11.1-F-ORDER | 预算生命周期审计排序是否依赖 SQLite 隐式 rowid；核对显式顺序字段、VACUUM 与重开回归 | 待核实，预置 P1 | 先查当前 main 和相关测试；若已解决则关闭并附证据，否则安排最小修复 PR |
| TD-PLATFORM-CODING-E2E | Coding Agent 真实仓库端到端产品验收 | P1 | 本地验收通过，证据见 [M3 交付报告](m3-delivery.md) |
| TD-MULTIAGENT-E2E | Multi-Agent 复杂任务协作与单 Agent 基线比较 | P1 | 纳入 M4 产品化里程碑 |
| TD-PLATFORM-REGISTRY-UI | Agent Registry、统一 API 和管理界面缺口评估 | P1 | 纳入 M5 产品化路线，按真实场景拆分 |
| TD-MEMORY-RAG | 长期 Memory / RAG 能力及权限边界评估 | P1 | 先定义场景和验收，不为技术名词单独建设 |

## 更新规则

- 每次 PR 合并、阶段验收或路线决策后更新本文件。
- 本文件只保留当前快照、活动工作、阻塞项和技术债；详细历史测试数字写入阶段验收报告或历史归档。
- 若与 GitHub 实时状态不一致，以实时状态为准并立即修订本文件。


### M6-A Coding Agent unified history — PR #157

- [Issue #156](https://github.com/Naxy/Agent-Engineering-Platform/issues/156) / [PR #157](https://github.com/Naxy/Agent-Engineering-Platform/pull/157) 已合入 main（`9618dad`）。
- Tested head: `fcee103757867c62af6945d2030995358bfdc626`; base main remains `b1d88d91d9cba2ecb31c03df777a72461188d48d`.
- GitHub Actions Run [49288926488](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/49288926488): 931 passed, 10 skipped; Ruff passed (Ubuntu / Python 3.11).
- Implements read-only, repository-scoped Coding Agent run history using the existing durable SQLite database. Configuration: `AEP_CODING_RUN_DATABASE` and `AEP_CODING_REPOSITORY_ID`. Missing configuration disables the feature without creating a database. Details expose only final-report counts, not raw report content.
- Windows 与 Chrome 验收已通过。专项 14 项通过，Windows 全量复测 927 项通过、14 项跳过，Ruff 通过。既有 SQLite 库的运行历史、最终报告摘要及 Agent 和 Workflow 回归验证见 [M6 验收记录](m6-product-acceptance.md)。

### M6-B 跨控制台集成旅程

- [M6 产品跟踪 #152](https://github.com/Naxy/Agent-Engineering-Platform/issues/152) 的浏览器集成旅程已在 `a796325` 上完成。Chrome 验证了真实检索工具、带依赖的 Workflow、统一 Runs、Trace、Agent 运行取消及控制台重启后的历史读取。详见 [M6 验收记录](m6-product-acceptance.md)。
- [PR #158](https://github.com/Naxy/Agent-Engineering-Platform/pull/158) 的验收记录已合入 main（`60f6fd5`）。

### M6-C 本地 MCP 工具

- 使用宿主 JSON 注册本地 stdio 服务的指定工具，将其加入现有目录。Agent 依旧通过版本定义显式绑定，Workflow 复用 Agent 版本。
- Windows 全量 932 项通过、14 项跳过，Ruff 通过。Chrome 已验证本地服务的注册、授权和失败路径。证据见 [M6 验收记录](m6-product-acceptance.md)，安装与使用步骤见 [README](../README.md)。后续 V1.0 验收跟踪预算与审计、Workflow 恢复以及目标环境发布演示。
