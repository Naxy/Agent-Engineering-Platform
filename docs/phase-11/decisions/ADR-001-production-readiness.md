# ADR-001 · Phase 11 候选设计

状态：提议，等待阶段审查。保留 Python Runtime 和 Java Host 职责边界，按 11.1–11.5 顺序实施。

## 11.1 持久化预算

进程内预算无法跨 Worker 对账。引入 `BudgetStore`，以租户、用户、Agent、Run 四层预算 ID 和稳定尝试 ID 表达一笔预留。请求数、Token、金额和并发槽在同一 SQLite 写事务检查并预留，任何层级不足整笔回滚。金额采用定标整数，明确精度、舍入和溢出。记录预留、结算、未决和审计事件；重复 ID 校验请求内容，重复结算返回原结果，同键不同内容拒绝。先证实未发往 Provider 才释放费用，未知结果保守记账并留待核对。接管按租约检查，过期回收区分并发槽和 Provider 费用。聚合与逐笔事件在同事务写入，审计查询按受信任作用域分页。SQLite 先支持单机并发与重启。PostgreSQL 可作为后续跨主机实现，需单独验证隔离级别、锁重试和迁移成本。普通计数器无法保存核对证据。保留进程内 API，持久实例首次配置显式启用，旧余额由可信证据初始化。风险包括热预算锁竞争、精度漂移和未知用量导致额度长期占用。

## 11.2 外部副作用

现有工具账本可围栏本地提交，目标系统提交状态仍可能未知。扩展已有 Registry、Ledger 和 Worker：PENDING → INTENT_RECORDED → RUNNING → SUCCEEDED / FAILED / OUTCOME_UNKNOWN；未知操作可进入 RECONCILIATION_REQUIRED。将稳定幂等键绑定租户、工具、运行与操作，记录受控摘要和状态。恢复先查目标；只有契约允许且幂等有效才重试；无查询或幂等能力时进入人工核对。全局重试无法保证副作用唯一。保留旧工具接口，新契约按工具声明启用；历史不确定记录保持原证据。主要成本为外部适配器及恢复流程维护。

## 11.3 可信身份

目前各宿主权限语义分散。由 Spring 认证和授权产生 Principal、TenantContext、UserContext，以版本化受控通道发送给 Python。每个对象操作验证租户、对象范围和当前权限，撤权要覆盖运行再入和缓存过期；定义用户与服务身份的授权边界。可扩展企业 IdP，避免自建凭据服务。先使用现有进程边界和认证适配器，部署时明确管道权限。迁移历史数据前核对归属，无证据记录隔离。风险为通道伪造、撤权竞态和跨租户迁移误绑定。

## 11.4 运维和恢复

复用回收 CLI、健康审计及备份代码，由同宿主服务监管器托管独立回收进程。Worker 停止接单后有界等待，超时按租约恢复。维护 SQLite 一致快照和独立恢复验证，避免在活跃目录执行恢复。将同机回收和多实例竞争通过已有锁协调；独立平台控制器只在有多宿主需求时再评估。迁移先让旧方式与新监管流程并行验证权限，正式启用时确认唯一服务配置。风险为状态目录访问过宽、磁盘耗尽和备份缺失相关数据。

## 11.5 可观测性和生产验收

复用 TraceStore、结构化日志、指标接口与可选 OTel。明确 Run、Task、Tool、Worker 关联，租户级记录进入授权审计。全量落日志会增加泄露和高基数风险。指标标签只使用固定枚举，分阶段启用导出端，同时验证无敏感正文并量化开销。故障注入和压测记录版本、资源上限、负载和通过阈值。旧 Trace 字段按版本过渡，不重新解释历史事件。

各项验收条件见 [分阶段验收计划](../acceptance-plan.md)。

SQLite 的即时写事务可能因已有写事务返回忙错误；预算调用应有界重试并保留原操作 ID。后续若采用 PostgreSQL Serializable，需在序列化失败时重试完整事务。 [SQLite 事务](https://www.sqlite.org/lang_transaction.html) · [PostgreSQL 事务重试](https://www.postgresql.org/docs/18/mvcc-serialization-failure-handling.html)

在线备份复用 SQLite 快照接口。指标采用有限标签组合，降低聚合状态成本。 [SQLite 在线备份](https://sqlite.org/backup.html) · [OpenTelemetry 指标基数](https://opentelemetry.io/docs/concepts/signals/metrics/)