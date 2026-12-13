# M5.4 · Agent Memory 与知识检索

## 产品目标
让用户能够为一个 Agent 显式保存可复用知识，在后续独立运行中检索，并从浏览器检查和删除这些记忆。

## 本阶段范围
- 本地 SQLite 持久化、按 Agent ID 隔离。
- 显式新增、列表、关键词检索和删除。
- 记录来源标签与创建/更新时间。
- 结果数量、内容长度和查询长度有上限。
- 检索结果作为不可信参考资料，不得成为系统指令或扩大工具权限。
- 由用户控制写入，不自动摄入全部聊天内容。

## 现有基础
复用 `agent_engineering.context.ContextManager` 的上下文预算与摘要能力；M5.4 不重建上下文压缩器。第一阶段先采用 SQLite 确定性关键词检索，不引入向量数据库、Embedding API 或外部付费依赖。

## 验收场景
1. 为 Agent A 显式保存一条项目事实。
2. 重启控制台/Store 后仍可读取。
3. 在另一次独立运行中检索该事实。
4. Agent B 无法检索或删除 Agent A 的记忆。
5. 删除后，列表和检索都不再返回该条记录。
6. 未绑定记忆工具的 Agent 无法调用记忆能力。

## 当前实现状态
- 已提交 SQLite per-Agent Memory Store 初始实现。
- 已增加持久化、隔离、检索排序、删除、输入限制及通配符处理测试。
- 已完成控制台 API：按 Agent ID 新增、列表、搜索和删除记忆。
- 已完成浏览器记忆管理界面：新增、搜索、列表和删除。
- 已完成显式 Agent 工具绑定：`memory_search`、`memory_save`；未绑定的 Agent 不会获得这两个工具。
- Worker 与 Workflow 执行均使用当前 Agent 的独立 memory scope。
- Memory 工具结果标记为 `untrusted_reference_data`，并在启用记忆工具时追加系统安全边界说明。
- 已增加 Store、API 生命周期、Agent 隔离、工具绑定及 Prompt 边界专项测试。
- 仍待执行专项/全量 pytest、Ruff 和浏览器端到端验收；不能将代码提交视为阶段验收完成。
