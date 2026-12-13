# M5.3 · GitHub 只读 Workspace Tools

M5.3 将 GitHub 仓库只读能力接入本地 Agent Workspace。工具由宿主注册，Agent 只能使用其 Agent 版本中明确绑定的工具；工具访问范围由宿主环境变量中的仓库白名单约束。

## 能力

- `github_list_open_pull_requests`：列出白名单仓库的开放 PR，单次最多 20 条。
- `github_get_pull_request`：读取 PR 标题、说明、状态和分支元数据。
- `github_list_pull_request_files`：读取 PR 变更文件及增删行统计，最多返回 50 个文件。
- `github_read_repository_file`：读取指定分支/标签/提交上的 UTF-8 文件，最大 128 KiB。

所有请求固定发往 `https://api.github.com`，只使用 GET。没有任意 URL、Shell、Git 写入、Issue/PR 写入、合并或推送能力。

## 配置

复制并编辑本地 `.env`（不要提交真实 `.env`）：

```dotenv
AGENT_GITHUB_ALLOWED_REPOS=Naxy/Agent-Engineering-Platform,acme/internal-service
GITHUB_TOKEN=github_pat_...
```

- `AGENT_GITHUB_ALLOWED_REPOS` 是逗号分隔的精确 `owner/repo` 白名单。缺省为空，GitHub 工具 fail closed。
- `GITHUB_TOKEN` 可选。私有仓库需要 Fine-grained Personal Access Token，并仅授予白名单仓库的 **Contents: Read-only** 和 **Pull requests: Read-only** 权限。公开仓库可不配置 Token，但会受到匿名 API 限流。
- Token 只从宿主环境读取，不由浏览器表单或 Agent 提供；不会返回给模型或写入工具结果。
- 修改配置后重启控制台和 Worker，使新配置生效。

## 安全与限制

- 仓库必须同时通过格式校验和宿主精确白名单校验。
- 请求超时为 5 秒；单个 API 响应上限 512 KiB；文件解码后上限 128 KiB。
- 不跟随 HTTP 重定向，避免凭据被转发到非预期主机。
- 文件路径拒绝绝对路径、空路径段、`.`、`..`、反斜杠和控制字符。
- API 错误只返回状态码或通用错误，不回显响应正文、请求头或 Token。
- 该功能面向本地单操作者控制台，不是多租户凭据代理；工具 allowlist 不能替代 GitHub Token 自身的最小权限配置。

## 浏览器演示

1. 配置仓库白名单，必要时设置只读 Token，然后重启本地控制台。
2. 在 Agent Console 创建 `Repository Analyst`。
3. 只勾选需要的 GitHub 只读工具。
4. 询问开放 PR 列表，例如：`List open pull requests in Naxy/Agent-Engineering-Platform`。
5. 让 Agent 读取某个 PR 的变更文件，再读取一个明确路径的文件并总结。
6. 创建另一个未绑定 GitHub 工具的 Agent，确认它不会获得这些工具 Schema 或执行权限。

## 验收边界

单元测试覆盖白名单、GET 固定端点、路径穿越、参数范围、超时、HTTP 错误脱敏、响应体大小限制、文件 UTF-8 解码和工具注册。真实私有仓库 Smoke Test 仅在宿主已配置合适只读 Token 时执行；不得为验收临时扩大 Token 权限。当前 PR 的 GitHub Actions Run `49082787927` 已失败，但未返回可用 job steps 或日志，失败原因尚未确认；因此不能据此判断测试是否执行或通过。不得用本地或静态检查冒充远程 CI。
