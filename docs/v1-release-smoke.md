# M6 · V1.0 候选包冒烟验收

从干净的 Git checkout 构建 Python wheel，在独立环境安装后执行本地冒烟。
脚本比对安装包与 checkout 内所有 Python 和 HTML 文件，然后用真实进程和
本地 HTTP 检查两个合并到 main 的入口。

- Agent 控制台注册定义、幂等提交、完成任务。终止并重启控制台进程后，重新读出同一 Agent 和结果。随后用四个并发客户端提交八条任务，逐一核对运行 ID 和输出。
- Coding Agent 在独立 Git 副本运行固定回放，记录首次测试失败和修复后的通过结果。两次计划审批与最终接收均由脚本输入。
- 恢复演练保存已审批待执行的 Coding run。原进程退出后，使用现有 SQLite 备份生成独立快照，并把数据库与相应工作区恢复到新目录。替代进程使用原运行 ID 完成验证和报告提交，脚本核对源库与快照内容未改动。

## 复现

```powershell
$work = Join-Path $env:TEMP ("aep-v1-" + [guid]::NewGuid().ToString("N"))
python -m pip wheel --no-deps --wheel-dir "$work/wheels" .
python -m venv "$work/venv"
$python = "$work/venv/Scripts/python.exe"
$wheel = (Get-ChildItem "$work/wheels" -Filter "*.whl").FullName
& $python -m pip install $wheel
& $python -I examples/v1_release_smoke.py --output "$work/smoke"
```

构建和安装需要预先备好 Python 依赖。冒烟执行使用本地 Demo 提供方，不调用模型服务。
`--output` 使用 checkout 外的新目录。运行需能从本地 Git 历史检出 M3 案例基线。
失败时返回非零退出码，`report.json` 记录候选 commit、失败阶段和诊断，
同目录保留控制台日志、SQLite 数据、Coding Agent JSON Lines 和实际 diff。

本地恢复场景覆盖审批完成、补丁尚未执行的恢复点。并发结果是单机小批次检查。
完整 V1.0 验收还包括生产身份边界、执行中故障、目标负载、产品能力矩阵与目标环境部署。

## 本地证据

实际构建并安装了提交 `1c6c3bc24a0fe096209cc5864d3881a0311f9153`
的 wheel，包元数据版本为 `0.1.0`。本次 wheel 的 SHA-256 为
`794e12e0f0a44cca0dcb7837cb170127a760ee5e209c647c617ba84b05bf967a`。

[执行报告](v1-release-smoke-results.json) 记录了 75 个匹配的包文件、控制台
幂等提交及重启后查询、Coding Agent 的退出码序列 `[1, 0]` 和最终验收。
另对临时虚拟环境里的 HTML 做了内容扰动。脚本在启动产品进程之前以
`installed_package` 阶段失败并返回 1，测试后还原了临时文件。

合并后针对 `main` 提交 `d813441f20b6a92f016b629ed902450cef557471`，
控制台、异步派发、Coding Demo 和 Multi-Agent 的相关回归通过 31 项。
候选分支专项测试通过 22 项，Ruff 通过。
候选分支全量 `python -m pytest -q` 通过 854 项，跳过 14 项。
跳过项为 Java 17+ JDK 缺失（1）、未配置预加载的 Docker 校验镜像（10）
和宿主无法创建符号链接（3）。GitHub 没有为 M5 合并提交运行 push 工作流；
候选分支采用本地验收。
