# M5 · 本地 Agent 控制台

通过浏览器注册 Agent，提交任务，查看运行状态与输出。注册项保存名称和系统指令。
各 Agent 版本的运行进入独立的 SQLite 队列，由现有 Async Runtime、Worker 和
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
供单机操作者使用。成本展示、Workflow 管理和 Memory/RAG 仍是后续工作。

## Agent Workspace 演示

1. 用 Demo 模式启动。在 **Agent name** 填写 `Budget calculator`，输入运算指令，
   选中 **calculator** 后点击 **Register agent**。页面显示当前使用的模型与配置来源。
2. 在 **Task** 输入 `Calculate: (1250 + 875) * 1.08`，点击 **Start run**。
   Demo 会调用绑定的本地计算器，结果为 `Calculation result: 2295.0`。
3. 点击 **Edit current version**，修改名称或指令后点击 **Save new version**。
   可查看旧版本、发起新版本任务，或从 **Run history** 打开旧运行查看原来的版本和结果。
4. 使用原数据目录重启，选择同一个 Agent，从历史重新打开两个版本的运行。
   选中的排队或执行中运行可点击 **Cancel run**。执行中的取消在安全边界生效。

API 用 `GET/POST /api/agents/{id}/versions` 读取版本配置和追加版本。追加时提供
字符串 `base_version`、名称、指令与可选工具。过期编辑返回 409。提交可显式指定字符串
`version`，省略时使用当前版本。同 Agent 的旧运行 ID 可重复查询及幂等提交。
`GET /api/agents/{id}/runs` 返回最新 50 条记录，`DELETE /api/agents/{id}/runs/{run_id}`
请求取消。`GET /api/configuration` 返回提供方类型、模型名称和配置来源。

## M5.1 验收记录

受测实现为 `d58f5a711bd5ebaed33f295026f6146606c59a1e`。
Windows 10 19045、Python 3.14.10、SQLite 3.50.4，使用 Playwright 1.66.0 和
Edge 159.0.4402.55。从干净 checkout 构建 wheel 并安装到新虚拟环境，再按
上面的浏览器步骤以 Demo 模式验收。计算由绑定的真实本机 calculator 执行。

| 浏览器场景 | 结果 | 运行 ID |
| --- | --- | --- |
| 版本 1 计算含税合计 | 2295.0 | `09b42117a0cb447683a7c307cf1e0a07` |
| 版本 2 计算修订后合计 | 162.0 | `6e7a5bec2bb346c4886644a701faa041` |
| 版本 2 除零 | 页面显示计算失败 | `42a657e9bfc049bab961852b587866e7` |

重启进程后从历史重新打开三次运行，原版本指令和结果仍可查看。首次浏览器
验收发现计算器将冒号之后的空格作为缩进解析；修复后加入空格回归并重新构建验收。
后端回归还覆盖旧数据库迁移、旧版排队任务保留原指令、同运行 ID 重试及排队取消。

`python -m pytest -q tests/test_agent_console.py tests/test_console_tool_binding.py tests/test_queue.py tests/test_async_dispatcher.py`
通过 53 项。GitHub Actions 未运行。

带 JBR 25.0.4.1、Docker 29.9.3 和本机 Alpine 3.20 镜像运行全量
`python -m pytest -q`，通过 880 项，跳过 3 项。跳过项均因 Windows
不允许创建符号链接。`python -m ruff check .` 通过。Docker 无验收容器残留。
使用同一 wheel 运行 `examples/v1_release_smoke.py` 通过，76 个包文件与源码
匹配，控制台并发 8/8 完成，Coding Agent 失败修复和备份恢复均通过。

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
