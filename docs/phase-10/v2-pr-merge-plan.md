# V2.0 · PR #95–109 合并计划

2026-12-06 核对 GitHub REST PR 元数据、Git 对象与 15 个 HEAD 的本地专项测试。
远程 main 为 `afb237289813ddf57ec9bd6e4ec04f54868b8926`，当前交付基线为
`800f33d1cec9738aab62626dabe801d46ddbf99e`。GitHub 报告 15 个 PR 全部开放、
未合并且对当前目标分支无文本冲突。每个子 PR 的 base SHA 都等于前置 PR 的 head SHA，
且是其 Git 祖先。#95 的分支前置已满足，#96–109 的前置代码存在于各自 Base，
仍待按顺序进入 main。

## 逐项核对

表中 Base 是当前目标。最终目标均为 main，只有对应前置进入 main 后才拟改目标。
专项测试在各 PR 原始 HEAD 的隔离目录运行，实际变更文件数均与 GitHub 一致。
15 个 HEAD 的 Ruff 均通过，专项数量因选集和环境不同可与描述中的历史数量不同。

| PR | 当前 Base | Head / SHA | 状态 | 专项通过 | 描述核对与合入风险 |
| --- | --- | --- | --- | ---: | --- |
| [95](https://github.com/Naxy/Agent-Engineering-Platform/pull/95) | `main` | `feat/phase-8-4-multi-agent-json-host` / `1434f44` | 开放，unstable | 13 | JSON Host 与描述一致。共享存储的执行归属和角色边界需评审。历史检查失败仍挂在此 HEAD。 |
| [96](https://github.com/Naxy/Agent-Engineering-Platform/pull/96) | `feat/phase-8-4-multi-agent-json-host` | `feat/phase-8-5-multi-agent-tracing` / `7028464` | 开放，clean | 13 | 尝试级 Trace 与描述一致。崩溃期间无法保证留下完成跨度。 |
| [97](https://github.com/Naxy/Agent-Engineering-Platform/pull/97) | `feat/phase-8-5-multi-agent-tracing` | `feat/phase-8-5-1-multi-agent-parent-trace` / `014b2dd` | 开放，clean | 15 | 父子跨度与描述一致。关联限于一次 resume 周期。 |
| [98](https://github.com/Naxy/Agent-Engineering-Platform/pull/98) | `feat/phase-8-5-1-multi-agent-parent-trace` | `feat/phase-8-5-2-multi-agent-scheduler-tracing` / `02abe16` | 开放，clean | 16 | 调度和等待跨度与描述一致。并发上限按本次 resume 计算。 |
| [99](https://github.com/Naxy/Agent-Engineering-Platform/pull/99) | `feat/phase-8-5-2-multi-agent-scheduler-tracing` | `feat/phase-8-6-resource-budgets` / `ff271a9` | 草稿，clean | 15 | 进程内预算行为与描述一致。原描述列出待验收命令，有重复导入排序历史。 |
| [100](https://github.com/Naxy/Agent-Engineering-Platform/pull/100) | `feat/phase-8-6-resource-budgets` | `feat/phase-8-6-2-async-agent-budget` / `a976125` | 草稿，clean | 31 | 请求数预算与描述一致。原描述“尚未在 Windows 验收”已过时。 |
| [101](https://github.com/Naxy/Agent-Engineering-Platform/pull/101) | `feat/phase-8-6-2-async-agent-budget` | `codex/phase-8-6-3-provider-usage` / `a9fbf6b` | 草稿，clean | 30 | 用量归一化与描述一致。缺省零估算缺少事前额度保护。 |
| [102](https://github.com/Naxy/Agent-Engineering-Platform/pull/102) | `codex/phase-8-6-3-provider-usage` | `codex/phase-8-6-4-model-pricing` / `23d2cbf` | 草稿，clean | 27 | Decimal 账本与描述一致。预算仍用浮点 USD，按运行和 Agent 汇总限于当前进程。 |
| [103](https://github.com/Naxy/Agent-Engineering-Platform/pull/103) | `codex/phase-8-6-4-model-pricing` | `codex/phase-8-6-5-budget-governance` / `17c4e36` | 草稿，clean | 31 | 预警、审计和降级与描述一致。硬限额和降级效果依赖估算与上游能力。 |
| [104](https://github.com/Naxy/Agent-Engineering-Platform/pull/104) | `codex/phase-8-6-5-budget-governance` | `codex/phase-8-7-run-intervention` / `39b8fa7` | 草稿，clean | 42 | 人工干预与描述一致。需明确工具账本的租约约束和死信重投权限。 |
| [105](https://github.com/Naxy/Agent-Engineering-Platform/pull/105) | `codex/phase-8-7-run-intervention` | `codex/phase-9-spring-host` / `8a1764b` | 草稿，clean | 6 | HTTP、角色与 Python 管道与描述一致。生产认证配置与超时语义需按文档检查。 |
| [106](https://github.com/Naxy/Agent-Engineering-Platform/pull/106) | `codex/phase-9-spring-host` | `codex/phase-10-validation-isolation` / `851c57b` | 草稿，clean | 26 | 真实 Docker 复验通过。要求可信镜像和宿主 Docker 引擎。 |
| [107](https://github.com/Naxy/Agent-Engineering-Platform/pull/107) | `codex/phase-10-validation-isolation` | `codex/phase-10-2-isolated-tools` / `ba18ba2` | 草稿，clean | 5 | 固定命令和只读 JSON 与描述一致。工具输出及其持久化属于敏感数据边界。 |
| [108](https://github.com/Naxy/Agent-Engineering-Platform/pull/108) | `codex/phase-10-2-isolated-tools` | `codex/phase-10-3-tenant-governance` / `d783403` | 草稿，clean | 28 | 租户角色和事务配额与描述一致。配额仅覆盖 HTTP 新任务准入。 |
| [109](https://github.com/Naxy/Agent-Engineering-Platform/pull/109) | `codex/phase-10-3-tenant-governance` | `codex/phase-10-4-sandbox-recovery` / `800f33d` | 草稿，clean | 2 | 真实崩溃回收通过。独立服务、临时文件与中断审计的运维闭环仍需补齐。 |

Git `patch-id --stable` 检查了 main 到 #109 的 59 个非合并提交。
一组重复补丁位于 #99 的导入排序提交 `a575626`、`77fd327`，未发现其他完全相同的
补丁 ID。逐项文件审查发现少量 JSON 校验辅助逻辑跨宿主重复，可另行合并公共实现。
重复的样式提交不要求重写既有分支。历史描述中的全量验收次数保留为历史记录，
最新实现重新跑全量和 Maven。另在 #95 与 #100 原始 HEAD 分别重跑全量，
结果为 569 通过、3 跳过，以及 595 通过、3 跳过。两者有相同的 3 项符号链接权限跳过，
Java 路径均已运行。#95 原历史记录 571/1，本次为 569/3，两次收集总数均为 572。

## Jon 批准后的合入步骤

1. 顺序执行 #95 → #96 → #97 → #98 → #99 → #100 → #101 → #102 → #103 →
   #104 → #105 → #106 → #107 → #108 → #109。每次只处理当前一个 PR。
2. 先处理 #95 的共享存储授权部署条件，核对历史失败检查及分支保护。
   该检查已失败，失败原因未从 Job 元数据确认。本地 13 项通过是独立证据。
   当前工作流匹配推送 main 和以 main 为 Base 的 PR。须先由 Jon 确认合入和 Actions
   处置，尤其是 #95 合入与后续 PR 改 Base 前。
   [历史检查](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/47509301982/job/145640645983)
3. 每轮确认前置 Head 已是实时 main 的祖先，再拟将当前 PR 改为 main。保留前置提交
   SHA 的合入方式最适合当前堆叠链。若保护规则要求 squash 或 rebase，应停止并提交
   后继迁移方案，避免后继 PR 重新包含前置补丁。保留前置分支到依赖它的后继完成改目标。
4. 改目标前后核对差异只包含该 PR 自身范围、冲突状态、审查和本地验收。草稿 #99–109
   在相应风险关闭或经批准限定部署边界后逐个转为可审阅状态。
5. 逐个核验合入 SHA 和状态文件。如果 main 漂移、合入差异扩大或检查策略拦截，暂停队列。

架构问题、严重程度与建议见 [Phase 8–10 架构审查](v2-architecture-review.md)。

## Phase 10.5 安全验收后复核

2026-12-06 重新读取 GitHub。#95–109 均开放、未合并，#99–109 仍为草稿。
全部 Head/Base 与表格一致。按当前 SHA 对 15 对分支分别执行祖先检查、
`git merge-tree --write-tree` 和差异文件核对，全部通过，前一轮风险继续适用于各原 PR。
远程 main 仍是 `afb237289813ddf57ec9bd6e4ec04f54868b8926`。

建议按原顺序逐个合并。只有 Jon 与小G批准安全交付和合并顺序后才启动队列。
在 #109 进入 main 后，再以独立 PR 审查 Phase 10.5，目标为届时的 main。
在 10.5 完成发布准备前，禁止把队列的中间提交部署到共享租户环境。
发布准备应核对可信租户身份、SQLite 同库账本和租约、外部写入工具的幂等契约、
严格预算的估算和价格配置，以及回收服务、目录 ACL、告警和审计保留。
任何需要触发 Actions 的合入或改目标须先由 Jon 批准。
本次安全验收所用代码及剩余限制见 [安全验收报告](phase-10-5-security-test-report.md)。

## 实际合并记录

时间为北京时间。Actions 因计费无法启动，Jon 授权逐个采用本地验收。

| PR | 原始 Head | main 合并 SHA | 时间 | 验收与依赖 |
| --- | --- | --- | --- | --- |
| #95 | 1434f4437062350ac3c43ae15013e6117defc78c | 690e83dcf46f2b09ad663eeaeffc80e2caa8b794 | 2026-12-06 09:02:37 | 569 通过、3 环境跳过，Ruff 通过，合并后 13 通过；#96 前置满足。 |
| #96 | 7028464c9823108025f98d1613d525863e4fe093 | e335d82009f9338406cfb6819ca8fd4f03d7c298 | 2026-12-06 09:06:04 | Python 3.11 572 通过、3 环境跳过，Ruff 通过，合并后回归 16 通过；#97 前置满足。 |
| #97 | 014b2dd5f9863022fa79dce8d0d87c8306bf3f06 | 28c4b3328fefb66a43ba80a9198dc72dfe7081d0 | 2026-12-06 09:08:48 | Python 3.11 574 通过、3 环境跳过，Ruff 通过，合并后回归 18 通过；#98 前置满足。 |
| #98 | 02abe16fbd0954daf93a53eedb3978d148ea07af | a7ee117152893bf9386ef4cb2695f44a2210b662 | 2026-12-06 09:11:27 | Python 3.11 575 通过、3 环境跳过，Ruff 通过，合并后回归 19 通过；#99 前置满足。 |
| #99 | ff271a97722d18c735cbfa7bdb41ffcc62d0254c | 7fade1d5480b1de65dc8fab0d85ca8e67f9df41c | 2026-12-06 09:13:53 | Python 3.11 590 通过、3 环境跳过，Ruff 通过，合并后回归 15 通过；#100 前置满足。 |

## 历史暂停记录

#100 原始 Head a976125467bba15c7151e581fcdc34a1a3ea75ed。本地专项 31 通过，
全量 594 通过、3 环境跳过、1 失败。tests/test_dispatcher.py:279 等待 Provider
启动事件超时。按停止条件保留草稿及其原 Base，待诊断通过后复验。#100 已在完整复验通过后合入，详见实际合并记录。
| #100 | a976125467bba15c7151e581fcdc34a1a3ea75ed | 330afe365a61326093437d0a377be1d535a2c218 | 2026-12-06 09:20:49 | 首次计时失败已单独及全量复验，Python 3.11 595 通过、3 环境跳过，Ruff 通过，合并后回归 39 通过；#101 前置满足。 |
| #101 | a9fbf6b983d13c5289c55df36aaafd12fdf543e4 | f3c509a7957cd2c25d33dc5b46a8de6cb981cd11 | 2026-12-06 09:23:15 | Python 3.11 612 通过、3 环境跳过，Ruff 通过，合并后回归 61 通过；#102 前置满足。 |
| #102 | 23d2cbf056191d344f4c4e921833f21ba443f357 | 695820a4f02594de96e1beac2a4ff89b489b67ac | 2026-12-06 09:25:38 | Python 3.11 624 通过、3 环境跳过，Ruff 通过，合并后回归 58 通过；#103 前置满足。 |
| #103 | 17c4e3638dff16ec8b28ce2a7606dbb8dd674842 | 57dd9b2650addd005eabdbbec51f9442301227cb | 2026-12-06 09:27:58 | Python 3.11 641 通过、3 环境跳过，Ruff 通过，合并后回归 75 通过；#104 前置满足。 |
| #104 | 39b8fa7ee512ed214105c9e390100004308e30ad | 560a7b1494bd0ae3316785c4811571c33c85c515 | 2026-12-06 09:30:32 | Python 3.11 647 通过、3 环境跳过，Ruff 通过，合并后回归 53 通过；#105 前置满足。 |
| #105 | 8a1764b25d2eaabbbce968c840469bd8120fdc32 | 13271327eb5f228a962d0bca9d746652a88d1bd3 | 2026-12-06 09:34:08 | Python 3.11 651 通过、3 环境跳过，Ruff 通过，Maven 4 通过，合并后回归 43 通过；#106 前置满足。 |
| #106 | 851c57be228960355443456f65eae8df8750040b | 2955af23d4da51580fec8e66120a90e254b7c8a0 | 2026-12-06 09:37:10 | Python 3.11 662 通过、3 环境跳过，Ruff 通过，真实 Docker 隔离及清理通过，合并后回归 26 通过；#107 前置满足。 |
| #107 | ba18ba2fee7aafc0fc480efb2410b7911d3aaeaf | edd5989ad10d0647540ea0f0ebbd50e037817cc5 | 2026-12-06 09:40:18 | Python 3.11 667 通过、3 环境跳过，Ruff 通过，真实 Docker 工具参数传递与取消单测通过，合并后回归 27 通过；#108 前置满足。 |
| #108 | d7834032a85783abfda72138a1e908c27be2d3cb | d3f741b17a111f0796ef635e3e3651e273674fc7 | 2026-12-06 09:44:06 | Python 3.11 669 通过、3 环境跳过，Ruff 通过，Maven 5 通过，合并后回归 45 通过；#109 前置满足。 |
| #109 | 800f33d1cec9738aab62626dabe801d46ddbf99e | f222e301d6bd42f9718afd2140e06b0f1ad36976 | 2026-12-06 11:39:06 | Python 3.11 671 通过、3 环境跳过，Ruff 通过，真实 Docker 崩溃恢复通过，合并后回归 29 通过；Phase 10.5 前置满足。 |

## Phase 10.5 独立合并记录

[PR #110](https://github.com/Naxy/Agent-Engineering-Platform/pull/110) 于北京时间 2026-12-06 11:58:51 合并。
原始 Head 208bb05733d51d31a2026b5aa1b69ddd1a14138f，main 合并 SHA f90e7a6404961875e0a1ab4b4b56cb385c21f48c。
GitHub Actions 因计费未启动，Jon 单独授权按本地验收合入。合并后专项 56 通过、Ruff 通过，
真实 Docker 故障恢复通过，未发现带验证标签的残留容器。
