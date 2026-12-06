# Phase 10.5 安全测试报告

基线 `800f33d`，审查文档 `1f9afef`。本报告只记录 Phase 10.5 的实际验收。

## P0.1 对象授权

2026-12-06 在 Windows 验收。Multi-Agent 专项 `python -m pytest -q`（三个 Multi-Agent
测试文件）20 通过。全量 `python -m pytest -q` 672 通过、3 跳过、0 失败，耗时 105.40 秒。
跳过均为环境符号链接权限；真实 Docker、Java 管道均运行。Ruff 全量通过。覆盖共享 SQLite
中的跨租户状态、报告和恢复拒绝，以及角色收回、伪造 ID、历史无归属记录、并发登记与同租户恢复。
实现提交 `5e730c3`。

## P0.2 Worker 工具账本围栏

2026-12-06 Windows 本地验收。账本、Agent、Worker、检查点及 Dispatcher 专项 47 通过。
Python 全量 676 通过、3 环境符号链接跳过、0 失败，耗时 111.96 秒。
Ruff 通过，Spring Boot Maven verify 5 项通过。测试包含真实 SQLite 锁等待、续期、
并发写入、接管及旧 Worker 迟到成功和失败。未知工具结果保持 RUNNING 待核对。
实现提交 `1aff210`。

## P0.3 严格预算准入

2026-12-06 Windows 本地验收。严格预算、原预算、定价、用量和 AsyncAgent 专项
81 通过。全量 `python -m pytest -q` 684 通过、3 环境符号链接跳过、0 失败，
耗时 109.51 秒。Ruff 全量通过。覆盖零估算、未知估算、缺失价格、保守结算、部分用量、
并发争抢、实际超额及结构化拒绝记录。
实现提交 `6afb720`。

## 沙箱生命周期与整体复验

2026-12-06，Windows 本机，Docker 本地 Alpine 3.20 镜像、JetBrains Runtime Java 和
Maven 3.9.9。专项为 `python -m pytest -q` 运行沙箱回收、验证、工具隔离、持久化验证、
严格预算、账本围栏及 Multi-Agent Host 测试文件，56 通过、0 跳过、0 失败。
全量 `python -m pytest -q` 691 通过、3 跳过、0 失败，119.83 秒。
跳过项为补丁及工作区测试所需的宿主符号链接权限。Windows junction 防护测试成功运行。
`python -m ruff check .` 通过。`mvn -o -B -f integrations/spring-host/pom.xml verify`
5 通过、0 跳过、0 失败。Python 全量包含 Java 管道和真实 Docker。

真实子进程与 Docker 覆盖创建前、创建后、运行中、删除后未记账的异常退出，
以及回收服务退出重启、两个实例竞争和活跃与过期容器并存。真实 Windows 文件系统覆盖
目录身份替换和 junction。共享 SQLite 和本机并发测试复验租户查询、旧 Worker 迟到写入、
预算争抢。受管审计不可写时的拒绝通过专项测试。验收后未发现带平台验证标签的残留容器。
受测实现提交 `9ecb0793047e420554f35f7394a9cbba6e32bda3`。

## 生产部署限制

- 历史无归属 Multi-Agent 记录需可信人工核对后再设计迁移。共享宿主必须从认证上下文提供租户。
- 工具账本围栏覆盖同库 SQLite 租约路径。实际外部副作用仍需要目标系统提供幂等或围栏能力。
- 严格预算需显式配置且限于同一进程的预算实例。无法回收已经提交给 Provider 的在途请求。
- 沙箱回收依赖同宿主的可信本机状态目录及启用的独立回收进程。多宿主协调、部署监管、
  告警和容量管理需按生产环境落实。异常目录和未登记旧资源由运维核对，未解决证据持续保留。

## 合并队列完成后的复验

2026-12-06 在 main f222e301d6bd42f9718afd2140e06b0f1ad36976 上应用 10.5，
受测审查提交 92526a3。运行时代码、测试和 Java 文件与安全分支 992f48f 一致。
Windows 本地 Python 3.11 全量 691 通过、3 宿主符号链接权限跳过、0 失败，128.23 秒。
安全专项 56 通过、0 跳过，Ruff 通过，Maven verify 5 通过、0 跳过。
真实 Docker 故障注入和 Windows junction 防护通过。无带平台验证标签的残留容器。
