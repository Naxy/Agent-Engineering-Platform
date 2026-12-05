# Phase 10 · Coding Agent 运维检查

按运行 ID 检查现有的单仓库 Coding Agent SQLite 数据库：

```powershell
python examples/coding_run_status.py path/to/coding.sqlite run-123
```

CLI 和 `inspect_coding_run(database, run_id)` 从同一快照读取运行、队列、租约和操作日志。
输出仅包含运维元数据。数据库以只读模式打开，退出码 1 表示运行 ID 不存在，
2 表示无法读取。查看源码差异和验证报告应通过宿主的报告权限。

| 运维信号 | 含义 |
| --- | --- |
| `awaiting_approval`，队列状态为空 | 方案已保存，等待显式审批。 |
| `publication_pending` | 审批已保存，但队列中尚无该运行。宿主可以用原审批决定重试发布。 |
| `worker_lease_active` / `queue_claim_expired` | 分别表示当前 worker 租约是否有效、排队任务的领取租约是否到期。 |
| `unresolved_operations` | 仍处于 INTENT、STARTED 或 UNKNOWN 的操作数量。使用既有恢复或人工复核流程。 |
| `final_report_committed` | 已提交成功的最终报告操作。队列完成状态单独显示。 |
| 队列状态 `dead` | 任务进入死信。运行状态与未解决操作可帮助定位所处阶段。 |

验收覆盖审批、发布失败、恢复发布、报告提交、过期领取和死信。CLI 在缺失数据库上报错，
并验证正常检查时数据库内容保持不变。
