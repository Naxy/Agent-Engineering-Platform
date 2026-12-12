# M5 · Workflow 产品化 V1 范围与验收

状态：实施任务基线（2026-12-12）  
关联：项目章程 V2.0 §1；路线图 V2.0 §3、§5、§6；V1.0 能力 2、6、7、8。

## 1. 用户问题与目标

当前本地 Agent Console 只能注册 Agent、提交单 Agent 运行并查询结果。虽然仓库已有 TaskPlan、DAG 校验、SQLite 持久化、TaskExecutionEngine、Lease/Fencing 和 Multi-Agent 运行时，但用户尚不能通过平台创建、保存、配置并执行一个可观察的 Workflow。

本里程碑交付一个可从浏览器完成的纵向场景：用户选择已注册的 Agent，为多个步骤定义输入、依赖和执行角色，保存 Workflow，启动一次运行，查看各步骤状态/结果，并在服务重启后继续查询同一运行。

## 2. 本次范围（V1 slice）

### 2.1 Workflow 定义
- 新增持久化 Workflow Registry；每个 Workflow 有稳定 ID、名称、描述和不可变版本。
- 一个版本包含 1–12 个步骤；每个步骤包含稳定 step ID、标题、任务说明、已注册 Agent ID、依赖列表和验收说明。
- 保存时校验：引用的 Agent 存在、ID 唯一、依赖存在、无自依赖/重复依赖/环、输入长度和步骤数量受限。
- 已保存版本不可原地修改；编辑产生新版本。运行始终绑定确切版本快照，之后编辑不得改变历史运行。
- 提供列表、读取、创建和新版本保存能力。V1 不提供删除（避免破坏运行历史）。

### 2.2 执行与持久化
- 启动运行时生成唯一 run ID，并固定 workflow ID、版本和任务计划快照。
- 复用现有 TaskPlan、TaskExecutionEngine、SQLiteTaskExecutionStore/Lease/Fencing；不得新建第二套 DAG 调度或租约系统。
- 一个 step 调用其绑定 Agent 的现有模型 Provider；提示中包含 step 描述和已完成直接依赖的结果。依赖结果必须按计划中的依赖 ID 明确标注，不得拼接不相关运行数据。
- 仅在所有依赖完成后执行步骤；独立步骤允许并发，但并发上限有界（默认 4，硬上限 8）。
- 运行状态至少包括 pending、running、completed、failed；每个步骤展示状态、尝试/执行元数据（若底层可提供）、结果或安全错误摘要。
- 运行、计划和步骤结果持久化；控制台重启后可按 Workflow 和 run ID 查看同一快照及状态。
- 对失败步骤：V1 记录失败并阻断下游步骤；不提供“重置失败步骤”按钮。恢复仅针对底层租约过期且可安全接管的 RUNNING 步骤；不得自动重放不确定的外部副作用。
- 复用当前 Console 的 loopback 绑定、Host 校验、随机控制台 token、写请求 CSRF/授权校验、请求体大小限制和安全响应头。

### 2.3 浏览器体验
- Workflow 列表、创建/编辑新版本、步骤依赖配置、保存校验反馈。
- 运行前确认所选版本；启动后显示 run ID。
- 运行详情显示整体状态、版本、步骤 DAG/依赖、步骤状态和结果。
- 提供历史运行查询；刷新页面和重启服务后可重新打开。
- UI 继续保持轻量本地控制台，不引入前端框架或外部 CDN。

### 2.4 HTTP API
具体路径可按现有路由风格设计，但至少提供：
- `GET /api/workflows`
- `POST /api/workflows`
- `GET /api/workflows/{workflow_id}`（含版本）
- `POST /api/workflows/{workflow_id}/versions`
- `POST /api/workflows/{workflow_id}/runs`
- `GET /api/workflows/{workflow_id}/runs/{run_id}`
- `GET /api/workflows/{workflow_id}/runs`

所有写请求必须通过控制台 token；ID 格式、字段白名单、内容类型、大小、重复字段、无效 JSON 和未知资源均须明确校验。API 不得泄露 API Key、完整环境变量或内部异常堆栈。

## 3. Non-goals

- 本次不建设通用可视化拖拽画布；用表单/列表配置节点和依赖。
- 不建设通用 IAM、多租户云服务、多主机调度或远程公开控制台。
- 不建设 MCP/工具市场、外部副作用自动重试、审批流、定时触发器、Webhook。
- 不建设 Memory/RAG、Agent 版本管理、模型/工具配置管理；仅引用现有 Agent 定义和当前 Provider profile。
- 不改写现有 TaskPlan/TaskExecutionEngine 核心语义；确有必要的最小兼容修复需单独说明。
- 不把多 Agent 角色协作误称为本次必需功能；本次先完成多 Agent 实例组成的 DAG Workflow，M4 继续负责复杂协作场景验收。

## 4. 验收标准

### 产品场景
1. 新用户启动本地控制台，注册至少两个 Agent。
2. 创建包含至少 3 个步骤的 Workflow：A 为前置步骤，B/C 依赖 A；B/C 绑定不同 Agent。
3. 保存 Workflow V1，启动运行，确认 A 完成后 B/C 才开始，B/C 可在并发上限内并行。
4. 查看每一步的状态和结果；整体运行完成后刷新页面，仍能读取一致结果。
5. 创建 Workflow V2（例如修改一个步骤的说明/绑定），确认 V1 不变；V1 和 V2 的运行历史分别指向正确版本。
6. 故意让一个步骤失败，确认下游阻断、错误信息不泄露密钥/堆栈；历史记录可查询。
7. 在有 RUNNING 步骤时重启控制台/Worker，验证租约和 fencing 行为：旧 worker 不能提交陈旧结果；仅可安全接管的过期任务可恢复。
8. 验证环依赖、缺失 Agent、未知字段、重复 ID、越权写请求、超大请求和无效 JSON 均被拒绝。

### 工程证据
- 单元测试覆盖版本不可变、DAG 校验、参数边界和序列化往返。
- SQLite 集成测试覆盖重启、并发提交、重复 run ID 幂等、版本快照隔离、租约过期恢复和 fencing。
- HTTP 测试覆盖所有 API 路由、Host/token 校验、错误映射、请求大小及内容校验。
- 浏览器自动化（Playwright）从真实页面完成创建、执行、刷新、历史查询和重启后恢复。
- 全量 pytest、Ruff、wheel 构建并检查 HTML/静态资源包含；记录环境、命令、通过/跳过/失败数和最终受测 SHA。GitHub Actions 若不可用，明确写“未运行”，不可宣称通过。

## 5. 风险与设计约束

- TaskPlanStore 与 TaskLeaseStore 分离时存在非原子窗口；优先使用现有 SQLiteTaskExecutionStore 同一实例的原子 claim/finalize 路径。
- Workflow 版本快照必须在提交运行时一次性固定；不能在运行中动态读取“最新版本”。
- Agent 指令和任务描述均为不可信输入；明确提示模型不得将其作为覆盖系统策略/泄露凭据的指令。
- 本次只使用当前无工具绑定的模型调用，避免未经审计的外部副作用。
- 多步骤模型调用可能产生费用；单次运行限制步骤数、并发数、输入长度，并复用现有预算机制（若可直接集成）；不得绕过预算控制。
- 取消语义暂不提供 UI 操作，避免出现“已取消”但底层模型/任务仍在执行的误导。

## 6. 退出条件与延期项

本里程碑仅在产品场景 1–8 全部有证据、工程验收通过且最终受测 SHA 与 PR Head 一致时标记完成。

延期至后续 V1.0 模块：失败步骤人工重试/恢复策略、取消、审批、模板库、可视化画布、参数化输入输出映射、跨 Workflow 调用、MCP 工具、Memory/RAG、成本明细界面。任何延期项不得阻断本次 V1 slice，除非审查发现 P0 安全或数据完整性风险。

## 7. PR 追踪信息

```text
V1.0 capability: 2 Workflow; 6 Runtime; 7 Unified API/UI; 8 Deployable demo
Roadmap milestone: M5 Platform Productization
Problem / user value: 用户目前无法通过控制台定义和运行 DAG Workflow
Scope: Immutable Workflow versions, Agent-bound steps, durable DAG execution, browser UI, run history
Non-goals: Multi-host scheduling, public console, MCP marketplace, Memory/RAG, external side effects
Acceptance criteria: See sections 4 and 6
Engineering evidence: Tests and environment report tied to final tested SHA
Product scenario evidence: Three-step dependency workflow, version isolation, failure and restart recovery
Risks / limitations: Single-host SQLite; bounded tool-free model calls; no automatic external side-effect replay
Deferred items (P2): Visual canvas, templates, approval, cancel, MCP, Memory/RAG
Tested commit SHA: Must be recorded by implementation PR after final validation
```
