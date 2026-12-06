# 项目接手

- 每个新会话先读取 [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md)。检查工作区、当前分支和 HEAD，获取 `origin` 并核对远程 `main` 与未合并 PR。
- 以实际 Git、GitHub 和代码状态校正项目状态文件，再推进当前阶段。保留已有工作区改动和 stash。
- 启动阶段、交付功能、验收、创建或合并 PR、调整分支或发现架构问题时更新项目状态。尽可能随代码一起提交。
- 使用独立分支开发每个阶段。用对应专项测试、`python -m pytest -q` 和 `python -m ruff check .` 完成本地验收。
- 每个阶段通过验收后，主动提交并推送该阶段的功能分支，核对远端分支指向已交付提交。
- 在 Actions 额度恢复且 Jon 明确批准前，以本地测试为交付依据，避免主动触发 Actions。
