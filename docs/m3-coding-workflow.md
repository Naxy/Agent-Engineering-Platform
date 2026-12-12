# M3 Coding Agent 用户指南

M3 提供单操作者命令行入口。它读取本地 Git checkout 的相关源码，
生成计划，在审批后用 SQLite 队列执行代码修改和验证，并提供 Git diff 供审查。
首次测试以非零退出码结束时，工作流将测试反馈和当前代码交给模型，
最多发起一次修复。修复计划需重新批准，最终 diff 需用户验收。

## 在自己的仓库运行

安装平台 Python 包，指定用于该任务的干净 checkout、可写的跟踪文件和可选的只读上下文。
每次执行使用 checkout 外的新数据库。运行计划、补丁和验证持久化到 SQLite，
stdout 提供 JSON Lines 报告。

```powershell
python -m pip install -e ".[dev]"
$python = (Get-Command python).Source
python -m agent_engineering.coding_workflow `
  --repo C:/checkouts/my-project --database C:/runs/task-01.sqlite `
  --env-file C:/config/model.env --trusted-local `
  --goal "Preserve the configured precision when formatting measurements." `
  --write src/formatting.py --context tests/test_formatting.py `
  -- $python -m pytest -q tests/test_formatting.py
```

沿用 Chat Completions 客户端的 `OPENAI_API_KEY`、`OPENAI_MODEL` 和
`OPENAI_BASE_URL`，也可使用对应的 `LLM_` 变量。指定的源码会发往配置的模型服务。
验证以本机用户权限运行生成的代码，`--trusted-local` 适用于可信项目和环境。
如果保存 stdout 日志，请放在 checkout 外。

在每个计划后输入 `approve`。测试通过后审查 diff 并输入 `accept`。
`delivery.status=accepted` 表示验收通过。失败和拒绝返回退出码 1，并保留
变更和日志供排查。交付报告包含起始 Git commit。操作者可在审查后提交，
再针对提交复跑测试。入口目前支持现存的已跟踪文件和一个验证命令。

## 复现真实仓库的失败修复

Demo 单独克隆本项目并切换至 C1 合并提交。从自然语言修改 `MetricPoint`，
使其拒绝重复标签键并保留排序。默认回放固定模型响应，首轮只拒绝重复键值对，
实际测试因不同值的重复键而失败，修复后同一个测试通过。

```powershell
$demo = Join-Path $env:TEMP ("aep-m3-" + [guid]::NewGuid().ToString("N"))
@("approve", "approve", "accept") |
  python examples/m3_metrics_workflow.py $demo |
  Tee-Object -FilePath "$demo.jsonl"
git -C "$demo/checkout" diff
Push-Location "$demo/checkout"
python -I "$demo/check.py"
Pop-Location
```

`$demo/run.sqlite` 保存两次运行。`$demo.jsonl` 保存计划、测试输出、Review diff
和最终报告。加 `--env-file` 以实时模型运行，使用交互审批，模型可在首轮完成任务。
可使用 `examples/coding_run_status.py` 和报告中的 `run_id` 检查单次运行。

本次交付的受测提交和实际执行结果见 [交付报告](m3-delivery.md)。
