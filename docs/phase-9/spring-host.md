# Phase 9 · Spring Boot 宿主

Spring Boot 提供 HTTP 认证与授权，通过共享 Java JSON Lines 管道向本机
Python 宿主发送已认证的 v2 请求。HTTP 接口继续使用 v1。Python 沿用 SQLite 任务队列、租约、检查点
和执行账本。Java 返回后，独立的 Python worker 继续处理已提交任务。

## 本地启动

需要 Java 17+、Maven 和已安装本仓库的 Python 环境。
[Spring Boot 3.5 系统要求](https://docs.spring.io/spring-boot/3.5/system-requirements.html)

```powershell
python -m pip install -e ".[async-openai]"
mvn -f integrations/spring-host/pom.xml verify
python examples/durable_async_worker.py --db data/agent-runtime.db worker --enable-interventions
```

在另一个终端配置 Spring Security。通过部署环境注入
`SPRING_SECURITY_USER_PASSWORD`，并为 Python worker 配置模型凭据。
Java 默认监听 `127.0.0.1`，认证使用 HTTP Basic。生产网络部署使用可信入口
的 TLS 与宿主身份管理配置。

```powershell
$env:SPRING_SECURITY_USER_NAME = 'local-operator'
$env:SPRING_SECURITY_USER_ROLES = 'RUN_SUBMIT,RUN_READ,RUN_CANCEL'
java -jar integrations/spring-host/target/spring-host-0.1.0.jar
```

Spring 可通过 `AEP_HOST_PYTHON` 选择 Python 可执行文件，通过 `AEP_HOST_DATABASE`
选择数据库。Java 与 worker 必须指向同一数据库文件，跨启动目录部署时使用绝对路径。
请使用已安装本项目的解释器。Spring 仅传递基本系统环境变量和本次请求密钥，
父进程的 `PYTHONPATH` 和模型凭据不会传给请求子进程。
`AEP_HOST_TIMEOUT` 设置单次管道超时，默认 `5s`。
`AEP_HOST_MAX_CONCURRENT` 设置并发上限，默认 8。
同一队列上的所有 worker 都需要启用干预才能处理运行中取消。

## HTTP 接口

| 方法与路径 | 角色 | 成功响应 |
| --- | --- | --- |
| `POST /v1/runs` | `RUN_SUBMIT` | 202，持久化并返回队列状态 |
| `GET /v1/runs/{runId}` | `RUN_READ` | 200，返回状态和尝试次数 |
| `GET /v1/runs/{runId}/result` | `RUN_READ` | 200 返回结果，202 表示结果尚未就绪 |
| `DELETE /v1/runs/{runId}` | `RUN_CANCEL` | 取消后返回 200，等待安全边界时返回 202 |
| `GET /v1/budgets` | `BUDGET_READ` | 200，返回当前租户账户层级、用量、待处理预留、生命周期事件与完整性检查摘要 |
| `GET /v1/budgets/reservations/{reservationId}` | `BUDGET_READ` | 200，返回当前租户范围内的脱敏预留与结算详情；其他租户的 ID 返回 404 |

提交使用 `application/json`，例如
`{"run_id":"demo-001","input":"23 乘以 19 等于多少？"}`。运行 ID 最长 128 个字符，
以 ASCII 字母或数字开头，其余允许 ASCII 字母、数字、点、下划线和连字符。
同一身份用同一 ID 和输入重试时复用任务。同一 ID 携带新输入会返回 409。
不同认证身份的运行 ID 隔离，查询其他身份的运行会返回 404。
Java 从已认证 principal 获取身份及授权，并通过可信的本机管道传递给 Python。

响应含 `version`、请求 `id` 及 `result` 或稳定的错误码。常见错误是 400
`invalid_params`、401 `unauthenticated`、403 `forbidden`、404 `not_found`、
409 `conflict`、413 `request_too_large`、502 `host_unavailable`、503 `busy`
和 504 `host_timeout`。超时结束本次查询进程。持久化入队可能已经成功，
可用同一身份、运行 ID 和输入查询或重试。

取消排队任务会立即阻止派发。运行中任务进入 `cancelling`，在检查点安全边界
停止后变为 `cancelled`。如果 worker 丢失租约，下一次调度会收尾取消。
正在执行的模型请求或工具调用可能先完成。如果运行先完成，保留已产生的结果，
后续取消请求返回冲突。
预算读取仅使用 `BUDGET_READ` 角色，并再次检查当前租户成员状态；查询固定从认证主体解析租户，不接受请求参数指定租户。分页上限为 100，接口只读，不返回数据库路径、原始提示词、provider attempt ID 或账本 fingerprint。账本缺失时返回 `configured=false`；账本 schema 损坏时 fail closed 并返回 503 `budget_unavailable`。本地 owner 模式也需要显式 `BUDGET_READ` 角色。

启用租户预算时，Python worker 使用与 Spring 相同的数据库和 host-owned 配置文件：

```powershell
python examples/durable_async_worker.py --db data/agent-runtime.db worker --budget-config path/to/budget.json
```

可选的租户成员映射和共享准入配额见 [Spring 宿主租户权限与配额](../phase-10/tenant-governance.md)。预算配置和运维检查见 [Persistent Runtime Budget](../phase-8/persistent-budget-runtime.md)。
