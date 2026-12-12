# M4 · 多角色交付审查

以 [M3 的真实执行记录](m3-execution.jsonl) 为输入，核对最终补丁、
失败到通过的测试证据、实时模型测试结果和用户验收。工程师检查补丁，
测试角色检查执行记录，Reviewer 等待两份结果落库后汇总。角色只接收
分配给各自的输入与已提交的上游结果，模型以无工具调用方式执行。

```powershell
python -m pip install -e ".[dev]"
$db = Join-Path $env:TEMP ("aep-m4-" + [guid]::NewGuid().ToString("N") + ".sqlite")
python examples/m4_release_review.py $db
```

可选 `--env-file C:/config/model.env`，让协作组和单 Agent 使用同一个实时模型。
默认使用本地可复现的证据解析。两组使用同样的四项校验规则。单 Agent 一次接收
全部证据，协作组进行三次角色调用，输出分别记录通过项与本次耗时。

Demo 预置一条过期的任务领取记录，模拟原 Worker 中断。替代协调器
根据同一执行 ID 恢复，汇总必须等两条上游结果提交后才执行。
真实子进程终止与租约接管另由 `tests/test_multi_agent.py` 验证。
数据库保留任务状态、角色绑定与结果。

## 首个场景的结果

受测提交为 `b9614cfacc3345b2992efc4f9c82e6e259440c9b`。

| 场景 | 多角色 | 单 Agent |
| --- | --- | --- |
| 本地证据解析 | 4/4，0.143 秒 | 4/4，0.00019 秒 |
| 实时模型 | 4/4，51.68 秒 | 4/4，9.38 秒 |

两次协作运行均从 1 项过期、1 项就绪和 1 项等待推进到 3 项完成，
并可从只读连接加载结果。实时模型的测试角色额外给出了与工程师相冲突的
补丁判断，Reviewer 在汇总时采纳了有补丁输入的工程师结论。模型角色没有工具，
产出仍可能包含超出分工的字段。这一次对照表明协作路径提供了分角色证据和
租约接管，单 Agent 则以更少的调用达到同样的场景得分。

[执行结果](m4-release-review-results.json) 保留了各角色输出、耗时、四项检查和接管前后状态。

Windows 10 19045，Python 3.14.10，SQLite 3.50.4。本地验收：

- `python -m pytest -q tests/test_multi_agent.py tests/test_multi_agent_host_json.py tests/test_multi_agent_tracing.py` 通过 20 项。
- `python -m pytest -q` 通过 853 项，跳过 14 项。测试环境缺 Java 17+ JDK（1），未配置预加载的 Docker 校验镜像（10），且不允许创建符号链接（3）。
- `python -m ruff check .` 通过。GitHub Actions 未运行。
