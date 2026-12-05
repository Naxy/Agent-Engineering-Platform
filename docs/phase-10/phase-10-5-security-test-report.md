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
