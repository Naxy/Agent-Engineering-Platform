# M6 · V1.0 候选包冒烟验收

从干净的 Git checkout 构建 Python wheel，在独立环境安装后执行本地冒烟。
脚本比对安装包与 checkout 内所有 Python 和 HTML 文件，然后用真实进程和
本地 HTTP 检查两个合并到 main 的入口。

- Agent 控制台注册定义、幂等提交、完成任务。终止并重启控制台进程后，重新读出同一 Agent 和结果。
- Coding Agent 在独立 Git 副本运行固定回放，记录首次测试失败和修复后的通过结果。两次计划审批与最终接收均由脚本输入。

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

这是候选包的首个冒烟场景。完整 V1.0 验收还包括生产身份边界、备份恢复、
负载测试、完整产品能力矩阵与目标环境部署验收。
