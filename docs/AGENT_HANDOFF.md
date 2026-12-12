# Agent Handoff — Agent Engineering Platform

**Repository:** \`Naxy/Agent-Engineering-Platform\`
**Canonical entry point:** this file
**Live snapshot:** [Project Status](PROJECT_STATUS.md)

## 当前交付与下一任务

- M3 Coding Agent：已有真实 Git 仓库任务闭环证据。
- M4 Multi-Agent：已有多角色交付审查及单 Agent 对照。
- M5 Agent Console：已有基础浏览器控制台。
- M6 集成候选 PR #138 已合并，main 为 \`5e6bf870fa6b46c317f9f851bbea18a36d0e6896\`。
- **当前产品任务：M5.1 Agent Workspace 产品闭环**，范围见 [路线图 V2.1](ROADMAP_V2.md)。
- **Phase 11.3-C3/C4、11.3-D/E、11.4、11.5 暂停**；仅 P0 例外。

## Mandatory startup

1. 读取本文件、\`PROJECT_CHARTER.md\`、\`ROADMAP_V2.md\`、\`PROJECT_GOVERNANCE.md\`、\`AI_ENGINEERING_AUTONOMY.md\` 和 \`PROJECT_STATUS.md\`。
2. 核对当前 main、分支、活动 PR/Issue 和受测 SHA；不要信任过期摘要。
3. 检查当前代码和测试，优先复用现有实现。
4. 确认任务属于当前路线图的 M5.1 范围。
5. 一次性记录已确认的任务范围后，连续实施，不为普通子任务等待 Jon。

## 当前最高优先级规则

- 产品主线优先；非 P0 工程治理暂停。
- Jon 选择唯一执行者（Codex 或小G）；不得自行交接。
- 执行者负责实现、测试、修复、文档和交付。
- 普通任务不重复确认、不逐项打断 Jon。
- 只有产品里程碑、重大范围/架构变化、P0 风险及必须授权的操作才提交 Jon。
- 旧 PR/Issue 不自动构成当前授权；与路线图 V2.1 冲突的旧任务不得继续执行。
- 代码未实际运行、测试未实际执行时必须明确标记，不能声称完成。

## 权限边界

未经 Jon 明确授权，不得合并 main、部署生产、执行破坏性数据操作、改变凭据/权限、产生重大外部成本或实施重大架构/产品范围变化。
