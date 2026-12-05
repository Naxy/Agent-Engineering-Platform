# Agent Engineering Platform 项目状态

- 仓库：[Naxy/Agent-Engineering-Platform](https://github.com/Naxy/Agent-Engineering-Platform)
- 本地工程：`C:\Users\wangx\Projects\Agent-Engineering-Platform`
- 目标：建设支持持久化恢复、观测、预算治理和企业系统集成的 Agent 平台。
- 架构：Python 同步与异步运行时、OpenAI 兼容 Provider、SQLite 执行存储、JSON Host 与 Java 管道。

## 当前状态

2026-12-05 接手。接手分支 `feat/phase-8-6-2-async-agent-budget` 位于 `a976125`，工作区干净，保留了两条已有 stash。远程和本地 `main` 均位于 `afb2372`，接手分支领先 43 个提交、落后 0 个提交。8.6.1 和 8.6.2 都在待合入的分支上。

8.6.3–8.6.5 已验收，等待堆叠 PR 审查。当前开发分支为 `codex/phase-8-6-5-budget-governance`，验收代码提交为 `be03a48`，基于 8.6.4 的 `23d2cbf`。当前 HEAD 在验收提交上追加本次状态更新，工作区无待提交的实现改动。

## 已实现阶段

| 阶段 | 内容、关键模块和测试 | 分支提交及 PR |
| --- | --- | --- |
| 8.4 | Multi-Agent JSON Host 权限与状态接口，`multi_agent_host_json.py`、`test_multi_agent_host_json.py` | `1434f44`，[#95](https://github.com/Naxy/Agent-Engineering-Platform/pull/95)，开放，目标为 main |
| 8.5 | 调度、恢复与父子 Trace，`multi_agent.py` 及 Multi-Agent 测试 | `02abe16`，[#98](https://github.com/Naxy/Agent-Engineering-Platform/pull/98)，开放，目标为 8.5.1 |
| 8.6.1 | 线程安全的进程内预算与原子预留，`resource_budget.py`、`test_resource_budget.py` | `ff271a9`，[#99](https://github.com/Naxy/Agent-Engineering-Platform/pull/99)，开放，无冲突，基于 8.5.2 |
| 8.6.2 | 异步模型请求额度、异常和取消结算，`async_agent.py`、`test_async_agent.py` | `a976125`，[#100](https://github.com/Naxy/Agent-Engineering-Platform/pull/100)，开放，无冲突，基于 #99 |
| 8.6.3 | 统一模型用量、未知用量和预算结算，`token_usage.py`、`test_token_usage.py` | `a9fbf6b`，[#101](https://github.com/Naxy/Agent-Engineering-Platform/pull/101)，开放（草稿），基于 #100 |
| 8.6.4 | 模型计价、缓存折扣、运行与跨 Agent 汇总，`model_pricing.py`、`test_model_pricing.py` | `23d2cbf`，[#102](https://github.com/Naxy/Agent-Engineering-Platform/pull/102)，开放（草稿），基于 #101 |
| 8.6.5 | 预算预警、超限阻断、低额度降级和审计，`resource_budget.py`、`async_agent.py`、`test_budget_governance.py` | `be03a48`，[#103](https://github.com/Naxy/Agent-Engineering-Platform/pull/103)，开放（草稿），基于 #102 |

## 当前任务

8.6.5 已通过本地验收并提交审查。共享预算支持预警、超限阻断与审计。输出或成本额度不足时，可配置较低输出上限作为降级策略。下一开发阶段为 8.7。

## 测试基线

`a976125` 于 2026-12-05 接手验收，594 通过、4 跳过，耗时 85.19 秒，Ruff 通过。597/1 与本次结果相差 3 个测试，均因当前执行环境无法创建符号链接。另一个跳过项为 Java 17+ JDK 缺失。

8.6.3 于 2026-12-05 验收，专项 71 通过，全量 611 通过、4 跳过，耗时 80.09 秒，Ruff 通过。跳过原因与接手基线一致。

8.6.4 于 2026-12-05 验收，专项 58 通过，全量 623 通过、4 跳过，耗时 81.55 秒，Ruff 通过。跳过原因与接手基线一致。

8.6.5 于 2026-12-05 验收，专项 100 通过，全量 640 通过、4 跳过，耗时 81.20 秒，Ruff 通过。跳过原因与接手基线一致。

## 已知限制

- 共享预算当前限于单进程，预算本身随进程退出丢失。
- Java 管道端到端测试依赖本地 Java 17+ JDK。
- Provider 可能只报告部分用量。正数估算用于调用前防护，实际开销仍可能超过估算。输出降级依赖网关支持请求级上限。
- 共享预算、成本账本和审计缓冲区只在同一进程内可见。生产持久化与执行隔离仍在后续路线中。

## 下一阶段

1. 已验收的 8.6.3–8.6.5 按堆叠依赖排队。跟踪 #99、#100 和前置阶段的合入状态。
2. 8.7 将人工暂停、审批和恢复接入 Durable Execution。验收状态可查询、重启后可恢复、重复恢复有幂等保护且审批动作可追溯。
3. 9.0 在现有 JSON Host 与 Java 管道基础上接入 Spring Boot。验收任务提交、异步查询、结果回传、超时取消和权限错误。
4. 10.0 验收生产执行隔离，包括文件系统与网络权限、资源限制、执行超时和审计。
