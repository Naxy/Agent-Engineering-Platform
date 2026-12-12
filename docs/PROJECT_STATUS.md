# Agent Engineering Platform 项目状态

> 唯一动态状态入口。目标与边界见 [项目章程](PROJECT_CHARTER.md)，阶段规划见 [路线图 V2.0](ROADMAP_V2.md)，执行规则见 [项目治理规范](PROJECT_GOVERNANCE.md)。历史记录见 [PROJECT_HISTORY.md](PROJECT_HISTORY.md)。

- 仓库：[Naxy/Agent-Engineering-Platform](https://github.com/Naxy/Agent-Engineering-Platform)
- 最后核对：2026-12-12
- 本次核对的远端 main：`bb159361e7150f229a5f9b81d9ce15bea884ccb4`
- 当前目标：Agent Engineering Platform V1.0；以真实产品能力和端到端验收为完成标准。

## 当前项目状态（权威快照）

| 工作流 | 状态 | 说明 |
| --- | --- | --- |
| M1 Agent 基础 | 核心已实现 | Provider、Agent Loop、Tool Calling；持续维护 |
| M2 Agent Runtime | 核心已实现 | Queue、Worker、Checkpoint、恢复、预算、Trace、Evaluation；生产验收按 Phase 11 收尾 |
| M3 Workflow / Coding Agent | 组件已实现，产品验收待完成 | 需要真实仓库需求到代码交付闭环 |
| M4 Multi-Agent | 基础框架已实现，场景验收待完成 | 需要复杂任务多角色协作端到端证据 |
| M5 Agent Platform | 部分实现 | 需补齐 Registry、统一 API/UI、Workflow 管理、Tool/MCP、Memory/RAG 产品能力 |
| M6 / V1.0 生产交付 | 进行中 | Phase 11 必要治理完成后统一验收 |

## Phase 11 当前状态

- 11.0：已合并。
- 11.1-A 至 11.1-F：已合并；11.1-F 生命周期审计显式排序字段、VACUUM 和数据库重开测试仍列为待核查技术债，需先核对当前 main 是否已解决。
- 11.2：已合并。
- 11.3-A：已合并（PR #128）。
- 11.3-B：已合并（PR #129，main 合并提交 `0240c263`）。
- 11.3-C：C1 PR #130 已于 2026-12-12 合并 main，合并提交 `29d09e9`（保留 C1 HEAD `05601d0` 的祖先关系）。C2 代码审查已于 2026-12-12 在实现受测 SHA `06c30cf` 上通过；Codex 本机专项/全量/Maven/Ruff 报告见 PR #132，小G未在本环境独立重跑。PR #132 已从 C1 stacked base 调整为 main，保持 Draft；最新文档 HEAD `97d192c`，运行时代码受测 SHA 不变。C3/C4 尚未开始，需另行授权。
- 11.3-D/E、11.4、11.5：待实施。按 [路线图 V2.0](ROADMAP_V2.md) 的边界和退出条件执行。

## 当前活动 PR 与下一步

- [PR #130：Phase 11.3-C](https://github.com/Naxy/Agent-Engineering-Platform/pull/130)：已合并，merge commit `29d09e9`。C1 任务书与证据见 [11.3 实施方案](phase-11/11.3-trusted-identity.md#c1--持久化授权核心任务书)。
- [PR #131：治理 V2.0](https://github.com/Naxy/Agent-Engineering-Platform/pull/131) 已于北京时间 2026-12-09 21:53 合入远端 main。
- [PR #132：Phase 11.3-C2](https://github.com/Naxy/Agent-Engineering-Platform/pull/132) 为独立 Draft，以 C1 分支 `05601d0` 为基线。最终受测 SHA 与复审请求见 PR 描述和讨论。Jon 授权范围仅含 C2。

- [PR #133](https://github.com/Naxy/Agent-Engineering-Platform/pull/133) 为独立的项目演示文档归档 Draft。

## 已知项目约束

- GitHub Actions 当前受账户计费限制，未运行的远程 CI 必须标记为未运行；使用本地验收并记录 OS、Python、Java/Maven、Docker、SQLite、命令、跳过原因和受测 SHA。
- 当前 SQLite/Worker 方案以单机或单主机可靠执行为边界，不宣称多主机分布式调度。
- 合并 main、生产部署、破坏性操作、重大架构/安全范围变更仍需 Jon 明确授权。
- P2 未来扩展进入技术债，不自动插入当前阶段。

## 正式技术债台账

| ID | 项目 | 级别 | 处理方式 |
| --- | --- | --- | --- |
| TD-11.1-F-ORDER | 预算生命周期审计排序是否依赖 SQLite 隐式 rowid；核对显式顺序字段、VACUUM 与重开回归 | 待核实，预置 P1 | 先查当前 main 和相关测试；若已解决则关闭并附证据，否则安排最小修复 PR |
| TD-PLATFORM-CODING-E2E | Coding Agent 真实仓库端到端产品验收 | P1 | 纳入 M3 产品化里程碑 |
| TD-MULTIAGENT-E2E | Multi-Agent 复杂任务协作与单 Agent 基线比较 | P1 | 纳入 M4 产品化里程碑 |
| TD-PLATFORM-REGISTRY-UI | Agent Registry、统一 API 和管理界面缺口评估 | P1 | 纳入 M5 产品化路线，按真实场景拆分 |
| TD-MEMORY-RAG | 长期 Memory / RAG 能力及权限边界评估 | P1 | 先定义场景和验收，不为技术名词单独建设 |

## 更新规则

- 每次 PR 合并、阶段验收或路线决策后更新本文件。
- 本文件只保留当前快照、活动工作、阻塞项和技术债；详细历史测试数字写入阶段验收报告或历史归档。
- 若与 GitHub 实时状态不一致，以实时状态为准并立即修订本文件。
