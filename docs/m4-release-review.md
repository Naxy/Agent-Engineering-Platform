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
