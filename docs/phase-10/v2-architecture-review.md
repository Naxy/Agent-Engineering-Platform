# V2.0 · Phase 8–10 架构审查

审查基线为 2026-12-06 同步的 10.4 远端 HEAD `800f33d`。结合各 PR 实际差异、
当前代码路径和本地验收。下表问题属于代码审查或部署条件，专项测试通过仅覆盖现有断言。
本轮记录问题和修复建议，供 Jon 和小G评审。

## 发现与建议

| 严重度 | 范围与证据 | 影响及建议 |
| --- | --- | --- |
| 高 | #95–98 Multi-Agent JSON Host。[`MultiAgentHostJsonAdapter._dispatch`](../../agent_python/src/agent_engineering/multi_agent_host_json.py) 只在 submit 检查角色，后续按执行 ID 调用 status、report、resume。[`MultiAgentCoordinator.submit`](../../agent_python/src/agent_engineering/multi_agent.py) 对计划和角色派生 ID。 | 多租户共用适配器及数据库时，方法权限缺少执行对象归属校验，可能读取其他租户的结果，或推进本账号无权使用的角色。生产共享存储前须持久化执行归属、在每个入口检查归属和角色，并补共享库负向测试。当前可限定每租户独立适配器和数据库。 |
| 高 | #104 及既有执行账本。[`AsyncAgent._run_tool`](../../agent_python/src/agent_engineering/async_agent.py) 可在 await 工具后先提交工具账本，外层随后检查 guard。[`SQLiteExecutionLedger._transition`](../../agent_python/src/agent_engineering/execution.py) 校验账本状态而没有工作租约 token。 | 租约丢失后的旧 worker 可能提交工具成功或失败证据。检查点写入有独立的 fence；工具账本仍需同事务校验租约和 token。对可写外部资源同时要求支持幂等键或 fencing 的工具契约。先增加旧 worker 迟到及并发接管测试。 |
| 高（严格配额部署） | #101–103。[`AsyncAgent._estimate_attempt`](../../agent_python/src/agent_engineering/async_agent.py) 的 Token 估算默认零，计价可不配置。[`ResourceBudget._check_limits`](../../agent_python/src/agent_engineering/resource_budget.py) 比较已消费、占用和当前估算。 | Token 或 USD 上限在无估算、缺用量或无价格时可能缺少事前阻断。共享锁保护进程内数值，实际用量超预留依然会越过阈值。建议显式严格策略，强制相关维度具备可信预留，对未知值 fail closed，并定义超额时后续行为。跨 worker 预算另需持久化事务基线。 |
| 中高 | #106–109。[`run_container_validation`](../../agent_python/src/agent_engineering/container_validation.py) 用宿主临时目录存放工作区和工具参数。[`SandboxRecovery.reap`](../../agent_python/src/agent_engineering/sandbox_recovery.py) 回收带标签容器，SQLite 只记录回收动作。 | 强制退出后临时输入仍可能留在磁盘；未启用配置或回收服务停机时孤立容器可能继续存在。建议持久化尝试及输入目录身份，单独保护并回收目录，提供回收心跳和可审计的恢复窗口。 |
| 中 | #95–98、#104 的 SQLite 租约操作。[`SQLiteTaskExecutionStore.finalize_task`](../../agent_python/src/agent_engineering/task_execution_store.py) 与 [围栏检查点保存](../../agent_python/src/agent_engineering/checkpoint.py) 在等待写事务前取默认时间。 | 写锁等待跨越租约截止时间且尚无新所有者时，事务可能使用过时的时间判断。已经更换 token 时会被拒绝。建议默认时钟在取得写事务后采样，保留显式测试时钟。增加 SQLite 写锁争用故障注入。 |
| 中 | #104–107 错误和结果存储。[`AsyncRunDispatcher`](../../agent_python/src/agent_engineering/async_dispatcher.py) 和 [Agent 工具账本](../../agent_python/src/agent_engineering/async_agent.py) 可持久化异常文本，[`IsolatedCommandTool`](../../agent_python/src/agent_engineering/isolated_tools.py) 会把受长度限制的 stdout 和 stderr 交给运行时。 | 外部错误与程序输出可能含敏感数据，影响有访问权限的诊断、备份、检查点和模型上下文。现有结构化事件以错误类型为主。建议按结果用途分流、默认写入稳定错误码，限制详情权限和保留期，增加伪敏感值泄漏断言。 |
| 中 | #108 [SQLite 准入](../../agent_python/src/agent_engineering/queue.py) 和 [Spring TenantDirectory](../../integrations/spring-host/src/main/java/aep/springhost/TenantDirectory.java)。租户解析由服务实例的启动配置决定，死信重投是另一个本地入口。 | 事务配额能防止并发超额，但不同实例配置不一致会产生不同准入决定。本地受信红驱可增加同租户任务。建议上线前同步配置版本，明确红驱是受审计例外或改为相同配额，区分队列容量与 worker 资源配额。 |
| 中低 | #98 的 [Multi-Agent 调度](../../agent_python/src/agent_engineering/multi_agent.py) 为每次 resume 创建受限线程池，DAG 由计划校验。 | 单次并发与每任务租约有保护，多次 resume 的总并发仍可能累加。角色 API 也没有接收外部写入的稳定幂等上下文。限制共享宿主并发，并为具副作用的角色透传幂等与租约语义。 |

## 已审查边界

- Multi-Agent 的 DAG 校验、依赖结果读取、租约续期及任务结果围栏位于现有调度路径。Trace 使用执行 ID、父跨度及内部调度跨度，脱敏错误类型；持久化失败不改变任务结果。硬崩溃可能缺少跨度，跨重启关联按执行 ID 查询。
- Provider 归一化保留未知和无效状态，缓存与推理子计数不会重复计价。超额仍记录实测值，低输出降级先重新预留。Decimal 成本账本与有界预算审计适合同进程诊断。
- 暂停、批准、拒绝和重投具有持久事务与重复命令检查。协作停止以已完成模型/工具检查点为边界。Worker 未启用干预选项时无法处理执行中暂停。
- Spring 宿主从认证主体派生权限和租户，默认回环监听。进程管道超时和业务取消是独立事件，稳定运行 ID 支持超时后的幂等查询。HTTP Basic 示例面向受信入口，生产部署需配置 TLS、认证体系和点位一致的租户政策。
- 同步和异步工具入口均在注册表执行前检查运行 allowlist；未配置 allowlist 时提供宿主注册的全部工具。运行级角色到工具权限的映射需要部署方配置。Docker 以固定镜像身份、禁网、只读根和声明文件快照运行，限制 CPU、内存、进程、输出及时间。固定 argv 和只读 JSON 分开降低越权命令风险。信任边界包含本机 Docker 管理权限、镜像及恢复目录。

建议先确认上述高严重度条件，再决定相关 PR 的生产启用范围。PR 合入计划与 Phase 10.5 方案可并行审阅。
