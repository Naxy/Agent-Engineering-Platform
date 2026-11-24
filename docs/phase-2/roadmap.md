# Phase 2 · Agent Engineering

## 目标

在 Phase 1 Agent Foundation 的基础上，继续把 Agent 从可运行的单机原型演进为可工程化扩展的系统。坚持模块化单体优先、先理解核心机制再引入框架，不提前拆分微服务，也不把 Redis 或多主机集群作为进入本阶段的前置条件。

## 基线

- Phase 1 已通过 PR #1 合并到 `main`。
- 基线 Commit：`394322924b166f0913b3e4da832979845ec91953`。
- 合并前 CI：74 tests passed，Ruff passed。
- Phase 1 当前具备 Provider / Tool Calling、Agent Loop、Runtime Events、Checkpoint / Resume、Execution Ledger、Worker Lease、SQLite Run Queue / Dispatcher。
- SQLite 方案当前定位为单机多进程协调原型，不宣称多主机生产级分布式调度。

## 推进顺序

### Gate 0：Phase 1 V1.1 Reliability Hardening

先针对 V1.0 已知边界做可靠性加固和验证，再扩大能力范围：

- 明确并测试 Worker Lease、Queue Claim、Checkpoint、Execution Ledger 的一致性边界。
- 完善恢复、租约丢失、进程异常退出和不确定工具结果的故障注入测试。
- 明确工具超时、取消语义、外部副作用幂等与对账策略。
- 评估并补齐安全边界：工具参数授权、敏感输入持久化保护、审计与人工审批接口。
- 对尚未实现的能力保持显式限制，不以文档描述代替真实实现。

### M2：Agent Runtime Engineering

目标：形成可持久化、可恢复、可追踪、可控执行的 Runtime V1，并为更复杂 Agent 能力提供稳定底座。

重点方向：

1. Context Management：上下文构建、Token Budget、历史压缩、检索注入与上下文隔离。
2. Task Planning：任务拆解、计划状态、步骤依赖、执行进度和失败恢复。
3. Evaluation：离线评测集、可重复运行、质量/成本/延迟指标、回归门禁。
4. Runtime Observability & Governance：统一 Trace、指标、审计、工具权限与人工审批边界。

### 后续扩展方向

- Multi-Agent：角色协作、任务委派、并行执行、消息协议、结果汇总与失败治理。
- AI Coding Agent：仓库理解、代码定位与修改、测试执行、差异审查和受控交付。

以上是能力演进方向，不代表本次提交即实现这些能力。每个子阶段均需单独拆解设计、代码、测试和验收标准。

## 工程约束

- 平台业务能力优先考虑 Java / Spring Boot；Agent 原理验证与 Worker 暂以 Python 为主。
- 优先保持模块化单体，不为技术时髦提前引入微服务。
- 新依赖必须说明必要性；优先标准库和可替换接口。
- 所有工具执行必须定义输入边界、权限、超时与错误语义；高风险动作保留人工审批。
- 每个能力必须有自动化测试、运行说明、设计记录和可验收成果。
- 不承诺 exactly-once；涉及外部副作用时必须依赖外部幂等键或对账机制。

## 本分支首批交付

1. 复核 Phase 1 V1.0 的已知限制并形成 V1.1 验收清单。
2. 建立 Context Management 的需求边界与设计方案。
3. 在实现前补充关键 ADR、测试策略和可观测验收指标。
