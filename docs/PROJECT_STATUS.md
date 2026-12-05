# Agent Engineering Platform 项目状态

- 仓库：[Naxy/Agent-Engineering-Platform](https://github.com/Naxy/Agent-Engineering-Platform)
- 本地工程：`C:\Users\wangx\Projects\Agent-Engineering-Platform`
- 目标：建设支持持久化恢复、观测、预算治理和企业系统集成的 Agent 平台。
- 架构：Python 同步与异步运行时、OpenAI 兼容 Provider、SQLite 执行存储、JSON Host 与 Java 管道。

## 当前状态

2026-12-05 接手。接手分支 `feat/phase-8-6-2-async-agent-budget` 位于 `a976125`，工作区干净，保留了两条已有 stash。远程和本地 `main` 均位于 `afb2372`，接手分支领先 43 个提交、落后 0 个提交。8.6.1 和 8.6.2 都在待合入的分支上。

当前阶段为 8.6.3，开发分支 `codex/phase-8-6-3-provider-usage` 从接手提交切出。

## 已实现阶段

| 阶段 | 内容、关键模块和测试 | 分支提交及 PR |
| --- | --- | --- |
| 8.4 | Multi-Agent JSON Host 权限与状态接口，`multi_agent_host_json.py`、`test_multi_agent_host_json.py` | `1434f44`，[#95](https://github.com/Naxy/Agent-Engineering-Platform/pull/95)，待合入 main |
| 8.5 | 调度、恢复与父子 Trace，`multi_agent.py` 及 Multi-Agent 测试 | `02abe16`，[#98](https://github.com/Naxy/Agent-Engineering-Platform/pull/98)，待合入 main |
| 8.6.1 | 线程安全的进程内预算与原子预留，`resource_budget.py`、`test_resource_budget.py` | `ff271a9`，[#99](https://github.com/Naxy/Agent-Engineering-Platform/pull/99)，开放，无冲突，基于 8.5.2 |
| 8.6.2 | 异步模型请求额度、异常和取消结算，`async_agent.py`、`test_async_agent.py` | `a976125`，[#100](https://github.com/Naxy/Agent-Engineering-Platform/pull/100)，开放，无冲突，基于 #99 |

## 当前任务

8.6.3 已通过本地验收。响应消息可附带 Token 用量，统一 Responses 和 Chat Completions 字段。AsyncAgent 原子结算已知用量，未知维度保守扣除已预留的估算并记录未知次数。代码与下述验收记录一并提交，PR 待创建。

## 测试基线

`a976125` 于 2026-12-05 接手验收，594 通过、4 跳过，耗时 85.19 秒，Ruff 通过。597/1 与本次结果相差 3 个测试，均因当前执行环境无法创建符号链接。另一个跳过项为 Java 17+ JDK 缺失。

8.6.3 于 2026-12-05 验收，专项 71 通过，全量 611 通过、4 跳过，耗时 80.09 秒，Ruff 通过。跳过原因与接手基线一致。

## 已知限制

- 共享预算当前限于单进程，预算本身随进程退出丢失。
- Java 管道端到端测试依赖本地 Java 17+ JDK。
- Provider 可能只报告部分用量。价格配置、预算策略和生产隔离是后续开发内容。

## 下一阶段

1. 8.6.3 统一用量并验证部分、缺失、无效、并发及异常结算，依赖 #100。
2. 8.6.4 在标准用量之上接入可配置模型计价，验收单请求、运行与共享汇总成本。
3. 8.6.5 增加预算预警、阻断、降级策略和审计，验收并发保护与应对超额。
4. 后续依次推进人工干预与恢复、Java / Spring Boot Host、生产执行隔离与治理。
