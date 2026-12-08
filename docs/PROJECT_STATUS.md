# Agent Engineering Platform 项目状态

- 仓库：[Naxy/Agent-Engineering-Platform](https://github.com/Naxy/Agent-Engineering-Platform)
- 本地工程：`C:\Users\wangx\Projects\Agent-Engineering-Platform`
- 目标：建设支持持久化恢复、观测、预算治理和企业系统集成的 Agent 平台。
- 架构：Python 同步与异步运行时、OpenAI 兼容 Provider、SQLite 执行存储、JSON Host 与 Java 管道。

## 当前状态

Phase 11.0 已通过 [PR #111](https://github.com/Naxy/Agent-Engineering-Platform/pull/111) 合入 main。
Phase 11.1-A 已通过 [PR #112](https://github.com/Naxy/Agent-Engineering-Platform/pull/112) 合入 main，合并提交 `cdbbe4e67906e3fd00c95305013f168a255997f0`。合并后预算专项 82 通过、全量 735 通过、3 环境跳过、0 失败，Ruff 通过。

Phase 11.1-B 已通过 [PR #114](https://github.com/Naxy/Agent-Engineering-Platform/pull/114) 合入 main，合并提交 `eaefa84bdbc9bfcf3e84177aac1c3b4c64e91019`。合并后预算专项 96 通过、全量 749 通过、3 环境跳过、0 失败，Ruff 通过。Schema v3 升级、失败回滚、数据库重开、审计保留，以及 ResourceBudget、严格预算和 Runtime 兼容性均通过。3 项跳过受 Windows 符号链接权限限制。GitHub Actions 因账户计费限制未实际执行测试，远程 CI 尚未验证。

**Phase 11.1-C** 已通过 [#117](https://github.com/Naxy/Agent-Engineering-Platform/pull/117) 合入 main，合并提交 `4e73f83597217e81282de8c857d834c4a3586685`。合并后专项 110 通过、全量 759 通过、3 环境跳过、0 失败，Ruff 通过。 [合并后验收 PR #118](https://github.com/Naxy/Agent-Engineering-Platform/pull/118)

**Phase 11.1-D：预算崩溃恢复**已通过 [#119](https://github.com/Naxy/Agent-Engineering-Platform/pull/119) 合入 main，合并提交 `aa2b7925bf77404e742b71a7c6374ced501d6cb8`。合并后专项 115 通过、全量 764 通过、3 环境跳过、0 失败，Ruff 通过。 [设计与验收](phase-11/11.1-d-budget-recovery.md)

**Phase 11.1-E：预算 Runtime 集成**已通过 [#120](https://github.com/Naxy/Agent-Engineering-Platform/pull/120) 合入 main，合并提交 `1e50163c79e4130f636f9f95da6524bc5fe9cc17`。合并后专项 78 通过、全量 773 通过、3 项因 Windows 符号链接权限跳过、0 失败，Ruff 通过。GitHub Actions 因账户计费限制未执行测试。 [设计与验收](phase-11/11.1-e-budget-runtime.md) [合并后验收 PR #121](https://github.com/Naxy/Agent-Engineering-Platform/pull/121)

**Phase 11.1-F：预算审计与运维。** [规格 #122](https://github.com/Naxy/Agent-Engineering-Platform/pull/122) 先合入 main，提交 `5ed8d5ebb3cb2878d34a51a293647b47dac015d6`。实施由 [#123](https://github.com/Naxy/Agent-Engineering-Platform/pull/123) 交付。 [设计与验收](phase-11/11.1-f-budget-audit-operations.md) · [运维手册](phase-11/operations/budget-operations.md)。

小G首轮审查要求完善释放指纹校验、CLI 授权边界和跨页快照语义。受测修订 `b083b50161ded42abdd910dd5a835dde79bb3a87` 的预算专项 135 通过、全量 788 通过、3 项因 Windows 符号链接权限跳过、0 失败。Java/Docker 专项 38 通过，Maven 5 通过，Ruff 通过，Python 3.11 运维兼容专项 15 通过。Actions 未运行。小G第二轮独立技术审查关闭全部三项意见，Jon 已授权按 #122、#123 的顺序合并。

**Phase 11.2 已合并并完成本地复验。** [实施 PR #126](https://github.com/Naxy/Agent-Engineering-Platform/pull/126) 合并提交 `6c1d28ec73ebb8d9e839c6614eaec4f840f7c62d`。该提交专项 103 通过，全量 817 通过、3 项 Windows 符号链接权限跳过、0 失败，包含 Java 管道和真实 Docker。Maven 5 通过，Ruff 通过，GitHub Actions 未运行。审计账本为 v2，过期待派发重试转入人工核对，现有 JSON 宿主接口未开放外部操作管理。 [设计及验收](phase-11/11.2-external-tool-side-effects.md) · [运维手册](phase-11/operations/external-tools.md)。

**Phase 11.3-A 已合入 main。** [实施 PR #128](https://github.com/Naxy/Agent-Engineering-Platform/pull/128) 合并提交 `c8b1b96fab2eeaaaa42cff26cd303468facdfa7a`。小G关闭环境继承与密钥生命周期审查意见，合并基线可信帧与 JSON 宿主专项 16 通过。设计记录保留在随实施进入 main 的 [PR #127](https://github.com/Naxy/Agent-Engineering-Platform/pull/127)。

**Phase 11.3-B 已合入 main。** [PR #129](https://github.com/Naxy/Agent-Engineering-Platform/pull/129) 在受审 HEAD `9b28a79` 通过独立复审，经 Jon 授权合并为 `0240c263b233c343b494c2af97839eab47bd32cd`。可信入口按租户和提交人检查对象。历史 A/v1 任务留待 D 阶段显式迁移。

合并基线本地复验：Python 专项 40 通过，全量 829 通过、3 项因 Windows 符号链接权限跳过、0 失败。Maven 7 项通过，Ruff 通过。远端 main 已核对，GitHub Actions 未运行。

**当前工作：Phase 11.3-C 服务身份、撤权与外部工具授权。** 从 B 合并提交创建独立分支 `codex/phase-11-3-c-service-authorization`。已确定持久授权、服务身份、Worker 撤权和外部操作的实施顺序及事务验收点。 [C 阶段启动计划](phase-11/11.3-trusted-identity.md#c-阶段启动)

2026-12-08 B 阶段合并前验收：最终受测提交 `9b28a79e6334d8ca812cd5e22e0ba95fbb23776e`，Python 专项 40 通过，全量 829 通过、3 项 Windows 符号链接权限跳过、0 失败，启用本机 Java 与 Docker 29.9.3。Maven 7 项通过，覆盖 Spring→Python 同租户异主体、跨租户及共享配额。Ruff 和 Git diff 检查通过，GitHub Actions 未运行。

小G第二轮复审指出策略版本历史引用和撤销后重新授权两项阻断，第三轮确认已解决。B–D 验收须检查递归触发器及不可变表冲突替换、策略指针只从 v 推进到 v+1，以及 owner 范围直接绑定受让主体。

2026-12-08 第二轮方案修订本地回归（仅文档改动）：外部工具、JSON 宿主和账本围栏专项 39 通过。Python 3.14.10 全量 817 通过、3 项因 Windows 符号链接权限跳过、0 失败，使用本机 Java 和 Docker 配置。Ruff 和 Git diff 检查通过。另用临时 SQLite 验证了三个范围的部分唯一索引及授权历史区间。

2026-12-08 A 阶段本地验收：受测实现提交 `e6d2f017a768bac07de601e24c5643141847c841`，已通过 [实施草稿 PR #128](https://github.com/Naxy/Agent-Engineering-Platform/pull/128) 提交小G独立审查。可信帧与 JSON 宿主专项在 Python 3.14.10 和 3.11.18 上各 16 通过；全量 827 通过、3 项因 Windows 符号链接权限跳过、0 失败。Ruff 和 Git diff 检查通过。Maven 5 项通过，覆盖 Spring Security 与真实 Java→Python 子进程。全量启用本机 Java 和 Docker 29.9.3。GitHub Actions 未运行。

小G首轮实施审查要求收紧 Python 子进程环境并验证 JVM 密钥生命周期。已采用系统变量允许列表，并补测哨兵变量隔离、连续启动使用不同 32 字节密钥、启动成功和失败后清理环境与字节数组。A 阶段继续沿用原有租户命名空间，B 阶段负责同租户对象授权。

复审修订本地验收：Maven 7 项、打包 JAR 本机 HTTP 5 项、Python 专项 16 项通过。首次并行验收有一项既有崩溃恢复测试失败，单独复跑 1 项通过，随后串行全量 827 通过、3 项 Windows 符号链接权限跳过、0 失败。Ruff 和 Git diff 检查通过。等待小G复审。

**单独跟踪的技术债。** 11.1-F 生命周期审计需评估显式持久化顺序字段，并增加 VACUUM 和重开数据库的回归测试。

自主协作规范：[AI_ENGINEERING_AUTONOMY.md](AI_ENGINEERING_AUTONOMY.md) · 统一接管入口：[AGENT_HANDOFF.md](AGENT_HANDOFF.md)

[Phase 11 路线](phase-11/README.md) · [验收基线](phase-11/acceptance-baseline.md) · [11.1-B 原子预算预留设计与合并后验收](phase-11/11.1-b-atomic-budget-reservation.md) · [11.1-F 预算审计与运维](phase-11/11.1-f-budget-audit-operations.md)

## 文档 PR 状态

- [PR #113](https://github.com/Naxy/Agent-Engineering-Platform/pull/113)：早期自主协作规范并入历史；现行规范由已合入的 #116 和统一接管文档维护。
- [PR #115](https://github.com/Naxy/Agent-Engineering-Platform/pull/115)：11.1-B 合并后验收归档于阶段文档，保留精确测试记录。
- #113、#115、#118、#121 已按顺序通过文档合并归档。当前交接规范保留，11.1-C 和 11.1-E 的独立历史验收记录已补入相应阶段文档。

## 历史接手记录

2026-12-05 接手。接手分支 `feat/phase-8-6-2-async-agent-budget` 位于 `a976125`，工作区干净，保留了两条已有 stash。远程和本地 `main` 均位于 `afb2372`，接手分支领先 43 个提交、落后 0 个提交。8.6.1 和 8.6.2 都在待合入的分支上。

2026-12-06 按 V2.0 同步 `codex/phase-10-4-sandbox-recovery`，本地与远端实施 HEAD
一致，均为 `800f33d1cec9738aab62626dabe801d46ddbf99e`。该 HEAD 包含实施提交
`7cc0797` 与状态更新。远程 `main` 为 `afb237289813ddf57ec9bd6e4ec04f54868b8926`。
两条既有 stash 保留。当时的交付分支 `codex/v2-handoff-review` 在该基线上追加审查文档。

## 已实现阶段与原始交付状态（历史）

| 阶段 | 内容、关键模块和测试 | 分支提交及 PR |
| --- | --- | --- |
| 8.4 | Multi-Agent JSON Host 权限与状态接口，`multi_agent_host_json.py`、`test_multi_agent_host_json.py` | `1434f44`，[#95](https://github.com/Naxy/Agent-Engineering-Platform/pull/95)，开放，目标为 main |
| 8.5 | 执行尝试 Trace，`multi_agent.py` 及 Multi-Agent 测试 | `7028464`，[#96](https://github.com/Naxy/Agent-Engineering-Platform/pull/96)，开放，基于 #95 |
| 8.5.1 | resume 父跨度与执行相关联的子跨度 | `014b2dd`，[#97](https://github.com/Naxy/Agent-Engineering-Platform/pull/97)，开放，基于 #96 |
| 8.5.2 | 调度分发与等待跨度 | `02abe16`，[#98](https://github.com/Naxy/Agent-Engineering-Platform/pull/98)，开放，基于 #97 |
| 8.6.1 | 线程安全的进程内预算与原子预留，`resource_budget.py`、`test_resource_budget.py` | `ff271a9`，[#99](https://github.com/Naxy/Agent-Engineering-Platform/pull/99)，开放，无冲突，基于 8.5.2 |
| 8.6.2 | 异步模型请求额度、异常和取消结算，`async_agent.py`、`test_async_agent.py` | `a976125`，[#100](https://github.com/Naxy/Agent-Engineering-Platform/pull/100)，开放，无冲突，基于 #99 |
| 8.6.3 | 统一模型用量、未知用量和预算结算，`token_usage.py`、`test_token_usage.py` | `a9fbf6b`，[#101](https://github.com/Naxy/Agent-Engineering-Platform/pull/101)，开放（草稿），基于 #100 |
| 8.6.4 | 模型计价、缓存折扣、运行与跨 Agent 汇总，`model_pricing.py`、`test_model_pricing.py` | `23d2cbf`，[#102](https://github.com/Naxy/Agent-Engineering-Platform/pull/102)，开放（草稿），基于 #101 |
| 8.6.5 | 预算预警、超限阻断、低额度降级和审计，`resource_budget.py`、`async_agent.py`、`test_budget_governance.py` | `be03a48`，[#103](https://github.com/Naxy/Agent-Engineering-Platform/pull/103)，开放（草稿），基于 #102 |
| 8.7 | 持久化暂停、审批、幂等恢复与操作记录，`queue.py`、`async_dispatcher.py`、`durable_async_worker.py` 及对应测试 | `fa39978`，[#104](https://github.com/Naxy/Agent-Engineering-Platform/pull/104)，开放（草稿），基于 #103 |
| 9 | Spring Boot 宿主、身份隔离、异步提交、结果和取消，`integrations/spring-host/`、`run_host_json.py` 及对应测试 | `34fb5ab`，[#105](https://github.com/Naxy/Agent-Engineering-Platform/pull/105)，开放（草稿），基于 #104 |
| 10.1 | Coding Agent 验证隔离、超时清理与操作审计，`container_validation.py`、`validation.py` 及对应测试 | `b968af7`，[#106](https://github.com/Naxy/Agent-Engineering-Platform/pull/106)，开放（草稿），基于 #105 |
| 10.2 | 同步和异步工具的容器命令适配、JSON 输入及取消清理，`isolated_tools.py` 及对应测试 | `1e44888`，[#107](https://github.com/Naxy/Agent-Engineering-Platform/pull/107)，开放（草稿），基于 #106 |
| 10.3 | 租户成员与角色、租户任务命名空间及原子准入配额，`TenantDirectory.java`、`run_host_json.py`、`queue.py` | `c1f8106`，[#108](https://github.com/Naxy/Agent-Engineering-Platform/pull/108)，开放（草稿），基于 #107 |
| 10.4 | 崩溃后容器回收、活跃进程保护与 SQLite 审计，`sandbox_recovery.py` 和真实 Docker 测试 | `7cc0797`，[#109](https://github.com/Naxy/Agent-Engineering-Platform/pull/109)，开放（草稿），基于 #108 |

## 合并执行记录（历史）

#95–109 全部依序合并。远程 main 为 f222e301d6bd42f9718afd2140e06b0f1ad36976。
Phase 10.5 已通过独立 PR #110 合入 main，最新 SHA 为 f90e7a6404961875e0a1ab4b4b56cb385c21f48c。
北京时间 2026-12-06 11:58:51 合并，合并后安全回归 56 通过、Ruff 通过，无验证容器残留。
合并前 Python 3.11 全量 691 通过、3 环境跳过，Maven 5 通过。原安全分支仍为 992f48f。
[逐项合并记录](phase-10/v2-pr-merge-plan.md)

- #109 已于北京时间 2026-12-06 11:39:06 合入 main。原始 Head：800f33d1cec9738aab62626dabe801d46ddbf99e；合并：f222e301d6bd42f9718afd2140e06b0f1ad36976。Python 3.11 671 通过、3 环境跳过，Ruff 通过，真实 Docker 崩溃恢复通过，合并后回归 29 通过。Phase 10.5 前置已满足。

- #108 已于北京时间 2026-12-06 09:44:06 合入 main。原始 Head：d7834032a85783abfda72138a1e908c27be2d3cb；合并：d3f741b17a111f0796ef635e3e3651e273674fc7。Python 3.11 669 通过、3 环境跳过，Ruff 通过，Maven 5 通过，合并后回归 45 通过。#109 前置已满足。

- #107 已于北京时间 2026-12-06 09:40:18 合入 main。原始 Head：ba18ba2fee7aafc0fc480efb2410b7911d3aaeaf；合并：edd5989ad10d0647540ea0f0ebbd50e037817cc5。Python 3.11 667 通过、3 环境跳过，Ruff 通过，真实 Docker 工具参数传递与取消单测通过，合并后回归 27 通过。#108 前置已满足。

- #106 已于北京时间 2026-12-06 09:37:10 合入 main。原始 Head：851c57be228960355443456f65eae8df8750040b；合并：2955af23d4da51580fec8e66120a90e254b7c8a0。Python 3.11 662 通过、3 环境跳过，Ruff 通过，真实 Docker 隔离及清理通过，合并后回归 26 通过。#107 前置已满足。

- #105 已于北京时间 2026-12-06 09:34:08 合入 main。原始 Head：8a1764b25d2eaabbbce968c840469bd8120fdc32；合并：13271327eb5f228a962d0bca9d746652a88d1bd3。Python 3.11 651 通过、3 环境跳过，Ruff 通过，Maven 4 通过，合并后回归 43 通过。#106 前置已满足。

- #104 已于北京时间 2026-12-06 09:30:32 合入 main。原始 Head：39b8fa7ee512ed214105c9e390100004308e30ad；合并：560a7b1494bd0ae3316785c4811571c33c85c515。Python 3.11 647 通过、3 环境跳过，Ruff 通过，合并后回归 53 通过。#105 前置已满足。

- #103 已于北京时间 2026-12-06 09:27:58 合入 main。原始 Head：17c4e3638dff16ec8b28ce2a7606dbb8dd674842；合并：57dd9b2650addd005eabdbbec51f9442301227cb。Python 3.11 641 通过、3 环境跳过，Ruff 通过，合并后回归 75 通过。#104 前置已满足。

- #102 已于北京时间 2026-12-06 09:25:38 合入 main。原始 Head：23d2cbf056191d344f4c4e921833f21ba443f357；合并：695820a4f02594de96e1beac2a4ff89b489b67ac。Python 3.11 624 通过、3 环境跳过，Ruff 通过，合并后回归 58 通过。#103 前置已满足。

- #101 已于北京时间 2026-12-06 09:23:15 合入 main。原始 Head：a9fbf6b983d13c5289c55df36aaafd12fdf543e4；合并：f3c509a7957cd2c25d33dc5b46a8de6cb981cd11。Python 3.11 612 通过、3 环境跳过，Ruff 通过，合并后回归 61 通过。#102 前置已满足。

- #100 已于北京时间 2026-12-06 09:20:49 合入 main。原始 Head：a976125467bba15c7151e581fcdc34a1a3ea75ed；合并：330afe365a61326093437d0a377be1d535a2c218。首次计时失败已单独及全量复验，Python 3.11 595 通过、3 环境跳过，Ruff 通过，合并后回归 39 通过。#101 前置已满足。

原 #100 时序失败在原用例、Dispatcher 专项及完整复验中未重现。同步 Dispatcher 路径未随 #100 修改。Phase 10.5 安全分支保留在 992f48f。

- #99 已于北京时间 2026-12-06 09:13:53 合入 main。原始 Head：ff271a97722d18c735cbfa7bdb41ffcc62d0254c；合并：7fade1d5480b1de65dc8fab0d85ca8e67f9df41c。Python 3.11 590 通过、3 环境跳过，Ruff 通过，合并后回归 15 通过。#100 前置已满足。

- #98 已于北京时间 2026-12-06 09:11:27 合入 main。原始 Head：02abe16fbd0954daf93a53eedb3978d148ea07af；合并：a7ee117152893bf9386ef4cb2695f44a2210b662。Python 3.11 575 通过、3 环境跳过，Ruff 通过，合并后回归 19 通过。#99 前置已满足。

- #97 已于北京时间 2026-12-06 09:08:48 合入 main。原始 Head：014b2dd5f9863022fa79dce8d0d87c8306bf3f06；合并：28c4b3328fefb66a43ba80a9198dc72dfe7081d0。Python 3.11 574 通过、3 环境跳过，Ruff 通过，合并后回归 18 通过。#98 前置已满足。

- #96 已于北京时间 2026-12-06 09:06:04 合入 main。原始 Head：7028464c9823108025f98d1613d525863e4fe093；合并：e335d82009f9338406cfb6819ca8fd4f03d7c298。Python 3.11 572 通过、3 环境跳过，Ruff 通过，合并后回归 16 通过。#97 前置已满足。

- #95 已于北京时间 2026-12-06 09:02:37 合入 main。原始 Head：1434f4437062350ac3c43ae15013e6117defc78c；合并：690e83dcf46f2b09ad663eeaeffc80e2caa8b794。Python 3.11：569 通过、3 环境跳过；Ruff 通过；合并后回归 13 通过。#96 前置已满足。
- Jon 授权 Actions 计费受限期间逐个使用本地验收。Phase 10.5 安全分支保留。

## Phase 10.5 历史计划与验收

V2.0 复验期间，#95–109 尚未合并。#95 有历史失败检查，#99–109 为草稿。
当时的计划是在 Jon 审批 PR 顺序、生产启用风险与 Actions 处置后逐个处理，
先审查高严重度问题及共享租户、严格预算、有副作用任务的生产准入条件，
再按正式任务书分段验收 10.5，并在完成后复核合并计划。
实施时先在安全分支验收三个 P0，再实施沙箱生命周期，原 PR 队列在实施期间冻结。
复核时 15 个 PR 的 Head、Base 和差异与当时计划一致。
[历史计划与实际合并记录](phase-10/v2-pr-merge-plan.md) ·
[技术方案](phase-10/phase-10-5-proposal.md) ·
[实施计划](phase-10/phase-10-5-security-plan.md)

P0.1 对象授权（`5e730c3`）和 P0.2 Worker 工具账本围栏（`1aff210`）已验收并推送。
P0.3 严格预算（`6afb720`）专项 81、全量 684 通过，3 环境跳过，Ruff 通过。
最终受测实现 `9ecb0793047e420554f35f7394a9cbba6e32bda3` 的安全专项 56 通过，
Python 全量 691 通过、3 环境跳过、0 失败，Ruff、Spring Boot Maven 5 项、
真实 Docker 和 Windows 故障注入均通过。[安全验收报告](phase-10/phase-10-5-security-test-report.md)

Phase 10.5 随 [PR #110](https://github.com/Naxy/Agent-Engineering-Platform/pull/110)
合入 main。原 [安全分支](https://github.com/Naxy/Agent-Engineering-Platform/tree/codex/phase-10-5-security-hardening)
保留在 `992f48f`。


## 历史测试基线

`a976125` 于 2026-12-05 接手验收，594 通过、4 跳过，耗时 85.19 秒，Ruff 通过。597/1 与本次结果相差 3 个测试，均因当前执行环境无法创建符号链接。另一个跳过项为 Java 17+ JDK 缺失。

8.6.3 于 2026-12-05 验收，专项 71 通过，全量 611 通过、4 跳过，耗时 80.09 秒，Ruff 通过。跳过原因与接手基线一致。

8.6.4 于 2026-12-05 验收，专项 58 通过，全量 623 通过、4 跳过，耗时 81.55 秒，Ruff 通过。跳过原因与接手基线一致。

8.6.5 于 2026-12-05 验收，专项 100 通过，全量 640 通过、4 跳过，耗时 81.20 秒，Ruff 通过。跳过原因与接手基线一致。

8.7 于 2026-12-05 验收，专项 74 通过，全量 646 通过、4 跳过，耗时 85.07 秒，Ruff 通过。跳过原因与接手基线一致。

Phase 9 的 Python 专项 45 通过，全量 651 通过、3 跳过，耗时 92.29 秒，Ruff 通过。在本地使用 IntelliJ 随附的 JDK 25 运行原有 Java 管道测试，现仅跳过 3 个受符号链接权限限制的测试。Spring Boot 集成测试 4 通过，Maven 以 Java 17 API 为编译目标。

Phase 10.1 于 2026-12-05 验收，专项 26 通过，全量 662 通过、3 跳过，耗时 103.76 秒，Ruff 通过。专项及全量均启用本地 Docker 29.9.3 和已预装 Alpine 镜像，真实测试验证网络隔离、只读挂载、非 root、资源限制、超时回收和持久化审计。Spring Boot Maven verify 回归 4 通过。

Phase 10.2 于 2026-12-06 验收。专项 31 通过，全量 667 通过、3 跳过，耗时 116.77 秒。真实 Docker 和原有 Java 管道均启用，跳过项为符号链接权限限制。Ruff 和 Spring Boot Maven verify 通过，Spring Boot 4 项通过。

Phase 10.3 于 2026-12-06 验收，专项 45 通过，Python 全量 669 通过、3 跳过，耗时 108.01 秒。真实 Docker 和 Java 管道已启用，跳过项为符号链接权限限制。Ruff 和 Spring Boot Maven verify 通过，Spring Boot 5 项通过。

Phase 10.4 于 2026-12-06 验收，专项 33 通过，Python 全量 671 通过、3 跳过，耗时 120.88 秒。真实 Docker 和 Java 管道已启用，跳过项为符号链接权限限制。Ruff 通过，Spring Boot Maven verify 5 项通过。真实宿主进程崩溃后成功回收，重复扫描安全。

V2.0 于 2026-12-06 在 `800f33d` 复验。Python 全量 671 通过、3 跳过，耗时 121.57 秒。
跳过项为符号链接权限限制。真实 Docker 29.9.3 与 Java 管道已启用，Spring Boot Maven verify
5 项通过，Ruff 通过。15 个原始 PR HEAD 的专项测试与 Ruff 均通过。#95 与 #100
原始提交另行完成全量复验，分别为 569 通过、3 跳过与 595 通过、3 跳过。

## 已知限制

- 进程内 `ResourceBudget` 随进程退出丢失。可选持久化预算使用单主机 SQLite。
- Java 管道测试需要 JDK。本机可使用 IntelliJ 随附的 JDK 25。
- Provider 可能只报告部分用量。正数估算用于调用前防护，实际开销仍可能超过估算。输出降级依赖网关支持请求级上限。
- 传统进程内成本统计与审计缓冲区只在该进程可见。持久化预算使用独立的账本与运维查询。
- 运行中暂停需在异步 dispatcher 启用，当前模型调用或工具会运行到安全边界。FAILED 检查点和不确定的工具结果仍需人工处理。
- 崩溃回收需要配置共享本机状态目录并部署独立回收进程。启用前的旧容器和宿主临时文件仍需运维核对。现有进程内工具沿用原权限。
- V2.0 审查发现共享 Multi-Agent 存储的对象授权、工具账本租约约束、严格预算配置、敏感错误详情和崩溃后临时资源管理问题。严重度、影响与修复建议见 [架构审查](phase-10/v2-architecture-review.md)。

## 下一阶段

- Phase 11.0 已通过 [PR #111](https://github.com/Naxy/Agent-Engineering-Platform/pull/111) 合入 main。
- Phase 11.1-A 已合并，合并后回归已通过。
- Phase 11.1-B 已合并并通过合并后验收。
- Phase 11.1-C 已合并，合并后回归通过。
- Phase 11.1-D 已合并并通过合并后回归。
- Phase 11.1-E、11.1-F、11.2、11.3-A 和 11.3-B 均已合入远端 main。当前启动 Phase 11.3-C。
