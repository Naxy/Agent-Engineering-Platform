# M5 · 本地 Agent 控制台

通过浏览器注册 Agent，提交任务，查看运行状态与输出。注册项保存名称和系统指令。
各 Agent 的运行进入独立的 SQLite 队列，由现有 Async Runtime、Worker 和
Checkpoint 执行。关掉浏览器或重启控制台后，可用原 Agent 和运行 ID 查看结果。

## 启动

```powershell
python -m pip install -e ".[dev]"
$data = Join-Path $env:TEMP ("aep-m5-" + [guid]::NewGuid().ToString("N"))
python -m agent_engineering.agent_console --data $data --demo
```

访问终端显示的地址。填写 **Agent name** 与 **Instructions**，注册后在 **Task**
输入任务，点击 **Start run**。页面显示运行 ID、状态、尝试次数与输出。
Demo 模式使用本地回显提供方。用 `--env-file C:/config/model.env` 替换
`--demo` 即可使用现有 Chat Completions 提供方配置。不同提供方或模型配置
使用各自的数据目录。运行数据与定义保留在 `--data` 指定的目录下。

## 本地 API

| 方法与路径 | 用途 |
| --- | --- |
| `GET /api/agents` | 列出定义 |
| `POST /api/agents` | 用 `name` 和 `instructions` 创建不可变定义 |
| `POST /api/agents/{id}/runs` | 用 `prompt` 与 32 位小写十六进制 `run_id` 入队 |
| `GET /api/agents/{id}/runs/{run_id}` | 查询状态、尝试次数与结果 |

写请求需要页面提供的 `X-Console-Token`。相同 Agent 下重复提交同一运行 ID
与输入会复用已入队运行，提交不同输入返回 409。控制台绑定 `127.0.0.1`，
供单机操作者使用。本次覆盖 Agent 注册、执行和结果查询。成本展示、工具绑定、
版本编辑、Workflow 管理和 Memory/RAG 仍是 M5 后续工作。

## 浏览器验收

在 Windows 10 19045、Python 3.14.10、SQLite 3.50.4 上运行，
使用 Playwright 1.66.0 驱动本机 Edge 159.0.4402.55。两次均从页面
注册 Agent、提交任务、读出完成状态和输出，再重启服务，用原 Agent 与运行 ID
从页面重新打开相同结果。

| 提供方 | 运行 ID | 输出 |
| --- | --- | --- |
| 本地 Demo | `5746d7fdfea74673933f40fbea81e2c1` | `Demo response: M5 console acceptance` |
| 实时模型 | `0ea74f6f95e6413494b97c5f8e92856a` | `CONSOLE_OK` |

受测实现为 `cca549ef764a9d1a7c0dbaaf673a8e8083dfde6e`。
`python -m pytest -q tests/test_agent_console.py tests/test_async_agent.py tests/test_async_worker.py tests/test_async_dispatcher.py tests/test_fenced_checkpoint.py`
通过 43 项，Ruff 通过。构建 wheel 并核对其中包含控制台 HTML。

`python -m pytest -q` 通过 854 项，跳过 14 项。当前环境缺 Java 17+ JDK
（1），未配置预加载的 Docker 校验镜像（10），且不能创建符号链接（3）。
GitHub Actions 未运行。受测实现之后的提交仅更新项目状态和验收文档。
