# Agent Engineering Platform 项目状态

- 仓库：[Naxy/Agent-Engineering-Platform](https://github.com/Naxy/Agent-Engineering-Platform)
- 本地工程：`C:\Users\wangx\Projects\Agent-Engineering-Platform`
- 目标：建设支持持久化恢复、观测、预算治理和企业系统集成的 Agent 平台。
- 架构：Python 同步与异步运行时、OpenAI 兼容 Provider、SQLite 执行存储、JSON Host 与 Java 管道。

## 当前状态

2026-12-05 接手。接手分支 `feat/phase-8-6-2-async-agent-budget` 位于 `a976125`，工作区干净，保留了两条已有 stash。远程和本地 `main` 均位于 `afb2372`，接手分支领先 43 个提交、落后 0 个提交。8.6.1 和 8.6.2 都在待合入的分支上。

已验收至 10.4。当前分支为 `codex/phase-10-4-sandbox-recovery`，基于 #108 的 `d783403`。远程 `main` 仍在 `afb2372`。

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
| 8.7 | 持久化暂停、审批、幂等恢复与操作记录，`queue.py`、`async_dispatcher.py`、`durable_async_worker.py` 及对应测试 | `fa39978`，[#104](https://github.com/Naxy/Agent-Engineering-Platform/pull/104)，开放（草稿），基于 #103 |
| 9 | Spring Boot 宿主、身份隔离、异步提交、结果和取消，`integrations/spring-host/`、`run_host_json.py` 及对应测试 | `34fb5ab`，[#105](https://github.com/Naxy/Agent-Engineering-Platform/pull/105)，开放（草稿），基于 #104 |
| 10.1 | Coding Agent 验证隔离、超时清理与操作审计，`container_validation.py`、`validation.py` 及对应测试 | `b968af7`，[#106](https://github.com/Naxy/Agent-Engineering-Platform/pull/106)，开放（草稿），基于 #105 |
| 10.2 | 同步和异步工具的容器命令适配、JSON 输入及取消清理，`isolated_tools.py` 及对应测试 | `1e44888`，[#107](https://github.com/Naxy/Agent-Engineering-Platform/pull/107)，开放（草稿），基于 #106 |
| 10.3 | 租户成员与角色、租户任务命名空间及原子准入配额，`TenantDirectory.java`、`run_host_json.py`、`queue.py` | `c1f8106`，[#108](https://github.com/Naxy/Agent-Engineering-Platform/pull/108)，开放（草稿），基于 #107 |
| 10.4 | 崩溃后容器回收、活跃进程保护与 SQLite 审计，`sandbox_recovery.py` 和真实 Docker 测试 | `7cc0797`，[#109](https://github.com/Naxy/Agent-Engineering-Platform/pull/109)，开放（草稿），基于 #108 |

## 当前任务

Phase 10.4 已验收并提交审查。独立回收进程使用本机进程锁保护活跃容器，按范围清理孤立容器，并把回收动作写入 SQLite。HEAD 在验收提交 `7cc0797` 上追加本次状态更新。

## 测试基线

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

## 已知限制

- 共享预算当前限于单进程，预算本身随进程退出丢失。
- Java 管道测试需要 JDK。本机可使用 IntelliJ 随附的 JDK 25。
- Provider 可能只报告部分用量。正数估算用于调用前防护，实际开销仍可能超过估算。输出降级依赖网关支持请求级上限。
- 共享预算、成本账本和审计缓冲区只在同一进程内可见。生产持久化与执行隔离仍在后续路线中。
- 运行中暂停需在异步 dispatcher 启用，当前模型调用或工具会运行到安全边界。FAILED 检查点和不确定的工具结果仍需人工处理。
- 崩溃回收需要配置共享本机状态目录并部署独立回收进程。启用前的旧容器和宿主临时文件仍需运维核对。现有进程内工具沿用原权限。

## 下一阶段

1. 已验收的 8.6.3–8.6.5 按堆叠依赖排队。跟踪 #99、#100 和前置阶段的合入状态。
2. 审查 8.7。验证暂停、恢复及审批在部署使用的所有异步 worker 上启用。
3. 审查 Phase 9 的 Spring Boot HTTP 宿主与 8.7 工作进程集成。
4. 10.1 审查 Coding Agent 验证隔离。
5. 10.2 审查同步和异步命令工具、模型参数隔离和取消清理。
6. 10.3 审查 Spring 宿主租户权限和未完成任务准入配额。
7. 10.4 审查沙箱回收。部署时验证独立回收进程、状态目录权限和审计保留策略。
