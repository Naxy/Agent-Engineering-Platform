# Phase 11 · Production Readiness

Phase 11 从已合并的 Phase 10.5 开始，按下列顺序交付。每阶段验收后再开始下一阶段。

| 阶段 | 交付目标 | 依赖 |
| --- | --- | --- |
| 11.0 | 统一工程基线、CI 状态、架构与验收文档 | Phase 10.5 已合入 main |
| 11.1-A | 持久化预算模型与 SQLite 存储接口 | 11.0 正式验收并合入 main |
| 11.1-B | 多层级原子预算预留 | 11.1-A 合并并通过回归 |
| 11.1-C | 预算结算、释放与生命周期管理 | 11.1-B 合并并通过合并后回归 |
| 11.1-D | 预算崩溃恢复与 Worker 接管 | 11.1-C 合并并通过合并后回归 |
| 11.1-E | 按需接入持久化预算的 Agent Runtime | 11.1-D 合并并通过合并后回归 |
| 11.1-F | 预算审计、投影一致性诊断与安全运维工作流 | 11.1-E 合并并通过合并后回归 |
| 11.2 | 外部工具副作用协议、幂等、核对与人工审批 | 11.1-A 至 11.1-F 完成并验收 |
| 11.3 | Spring 可信身份、Python 权限和租户审计 | 11.2 验收 |
| 11.4 | 回收服务、Worker drain、数据库运维及恢复 | 11.3 验收 |
| 11.5 | Trace、日志、指标、告警、压测与生产验收 | 11.4 验收 |

[11.2 设计与验收](11.2-external-tool-side-effects.md) · [11.3 实施方案](11.3-trusted-identity.md) · [架构](architecture.md) · [候选 ADR](decisions/ADR-001-production-readiness.md) · [本地验收](acceptance-baseline.md) · [分阶段验收计划](acceptance-plan.md) · [运行手册](operations/README.md)
