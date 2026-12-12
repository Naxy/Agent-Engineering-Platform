# Agent Engineering Platform 项目状态

> 唯一动态状态入口。目标与边界见 [项目章程](PROJECT_CHARTER.md)，当前执行路线见 [路线图 V2.1](ROADMAP_V2.md)，执行规则见 [项目治理规范](PROJECT_GOVERNANCE.md)。历史记录见 [PROJECT_HISTORY.md](PROJECT_HISTORY.md)。

- 仓库：[Naxy/Agent-Engineering-Platform](https://github.com/Naxy/Agent-Engineering-Platform)
- 最后核对：2026-12-12（UTC）
- 当前 main：\`5e6bf870fa6b46c317f9f851bbea18a36d0e6896\`
- 当前目标：Agent Engineering Platform V1.0；产品主线优先，按路线图 V2.1 执行。

## 当前最高优先级决策

- 产品开发优先；Phase 11.3-C3/C4、11.3-D/E、11.4、11.5 及其他非阻断性工程治理暂停。
- 只有 P0 安全、数据完整性、凭据泄露、越权、错误副作用或核心功能不可用可打断产品开发。
- Jon 决定由 Codex 或小G担任当前任务的唯一执行者；执行者自主完成实现、测试、修复和交付，不做常规来回交接。
- 普通开发不逐项请求 Jon 确认；仅关键产品里程碑和重大风险/授权事项提交 Jon。
- PR/Issue/分支/文档/测试数量不作为产品完成证明。

## 已交付产品基线

| 能力 | 已有证据 | 当前判断 |
|---|---|---|
| M1 Agent 基础 | Provider、Agent Loop、Tool Calling | 核心基础已实现 |
| M2 Runtime | Queue、Worker、Checkpoint、恢复、预算、Trace、Evaluation | 核心基础已实现；不扩建非 P0 治理 |
| M3 Coding Agent | [M3 交付报告](m3-delivery.md) | 已有真实仓库任务闭环本地证据；后续以产品入口集成为主 |
| M4 Multi-Agent | [M4 验收](m4-release-review.md) | 已有多角色交付审查及单 Agent 对照；后续集成至 Workflow 场景 |
| M5 Agent Console | [控制台说明](m5-agent-console.md) | 已有单机 Agent 注册、运行、查询和重启后查询；仍缺完整产品化 |
| M6 集成 | [PR #138](https://github.com/Naxy/Agent-Engineering-Platform/pull/138) | 已合并，merge commit 为当前 main；不代表 V1.0 全部验收 |

## 当前产品阶段

**当前执行阶段：M5.1 Agent Workspace 产品闭环。**

目标：在现有 Agent Console 上做最小增量，使用户能在浏览器创建/配置可复用 Agent、提交任务、查看状态/结果和历史。优先复用现有 Runtime 与 Tool 能力；不引入新 Worker/Lease/Fencing/IAM 基建。

下一阶段顺序：
1. M5.1 Agent Workspace 产品闭环。
2. M5.2 Workflow 最小可用产品切片。
3. M5.3 Tool 集成与可控执行。
4. M5.4 Context / Memory / RAG 真实场景。
5. M6 统一部署、演示和 V1.0 八项验收。

## 暂停的工程治理

- Phase 11.3-C3/C4、11.3-D/E、11.4、11.5：暂停。
- 通用 IAM、租户审计泛化、多主机调度、额外治理门禁和非阻断性能优化：暂停。
- 仅 P0 风险允许最小范围修复，修复后回到原产品任务。

## GitHub 当前工作项（需区分历史提案与当前授权）

- PR #138：已合并；merge commit \`5e6bf870fa6b46c317f9f851bbea18a36d0e6896\`。
- PR #139 / Issue #140：此前的 M5 Workflow V1 规格和实施任务未合并、未实现；其原范围含较重的租约/Fencing/恢复专项。**按路线图 V2.1 重新收敛前，不得按旧 Issue 直接实施。**
- PR #141：旧版状态同步文档 PR，内容与本状态文件及 V2.1 决策更新需重新对齐；不得当作产品交付。
- GitHub Actions 受账户计费限制，远程 CI 未运行；本地验证须记录环境和受测 SHA。

## 下一执行任务

M5.1 Agent Workspace 产品闭环。具体任务拆分及验收以路线图 V2.1 为准。代码执行必须由 Jon 选择的唯一执行者完成；当前环境无法运行本地构建/测试时，必须明确说明，不得声称完成。

## 状态更新规则

每次产品里程碑交付、关键 PR 合并、P0 修复或用户批准的路线变化后更新本文件。以 GitHub 实时状态为准；过期记录及时修订。
