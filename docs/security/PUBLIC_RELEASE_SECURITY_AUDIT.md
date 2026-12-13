# 公开发布安全审查报告（Public Release Security Audit）

- 仓库：`Naxy/Agent-Engineering-Platform`
- 审查授权：FULL 范围审查 + Git 历史处理授权 REWRITE + 目标仓库 PUBLIC
- 审查时间：2026-12-13 21:30–22:10（北京时间）
- 受测提交：`71c9b0dc354ea065aa348dc93e2f285a59518b85`（`feat/m6-unified-run-history` HEAD）
  - 该提交工作树与 `origin/main`（`b1d88d9`，PR #154 合并提交）**完全一致**，因此审查结论对 main 同样成立
- 审查执行：本地智能体独立完成分析、修复、扫描、测试与报告
- 仓库可见性：**保持 Private**，本任务未修改任何可见性设置

## 0. 结论摘要

| 项 | 结果 |
| --- | --- |
| P0（真实凭据泄漏 / 越权 / 数据暴露 / 历史残留） | **0 项** |
| P1（公开前必须满足的条件） | 3 项：2 项已在本分支修复，1 项需本人决策（License） |
| P2（不阻碍公开的优化建议） | 7 项，见 §12 |
| 当前文件敏感信息 | 受版本控制文件 0 项；被忽略的本地环境文件 2 项（未入库） |
| 全部 Git 历史敏感信息 | 0 项（1443 个提交 / 7213 个 blob / 含 147 个 PR head） |
| Git 历史重写 | 未执行（经全量扫描确认无内容可清除），原因为避免无意义破坏有效历史，见 §7 |
| 全量测试 | 922 通过、14 环境性跳过 |
| Ruff | 通过 |
| 依赖已知漏洞 | 0（25 个依赖） |

**公开发布建议：有条件可公开。** 待 §11 的 1 项 P1 决策完成后即可切换可见性；不存在 P0 阻塞项。

---

## 1. 仓库原始状态

| 项目 | 值 |
| --- | --- |
| Git 根 | 仓库根（工作区唯一） |
| 审查开始时分支 / HEAD | `feat/m6-unified-run-history` / `71c9b0d` |
| 审查开始时工作区 | 仅 1 项未跟踪目录 `.agent-workspace/`（本地运行数据），无已修改文件 |
| 提交总数（全部引用） | 1443 |
| 引用总数 | 248（本地分支 82、远程跟踪 158、tag 1、stash 1、其他命名空间 6） |
| Tag | `v0.1.0`（1 个） |
| Stash | 1 条（`stash@{0}`，位于 `codex/phase-10-sqlite-backup`，内容为空 diff，已保留） |
| Worktree | 20 个（含若干历史遗留临时 worktree，未做清理以免影响本地工作） |
| 远端 | 仅 `origin` → GitHub 私有仓库 |
| GitHub PR 引用 | 147 个 `refs/pull/*/head`，全部可在本地对象库解析 |
| Git LFS | 未启用（无 `.gitattributes`，无 `.git/lfs`） |
| 交付物大小 | 353 个受跟踪文件，pack 2.17 MiB |

审查期间未使用 `git reset --hard`、`git clean`、`git checkout --` 等破坏性操作，未丢弃任何未提交修改、stash 或分支。

### 1.1 备份清单

| 备份 | 内容 | 校验 |
| --- | --- | --- |
| 镜像裸仓库 | 全部 248 个引用 + 全部对象（`git clone --mirror`） | `rev-list --all --count` = 1443 |
| 全引用 bundle | `--all`（含 worktree HEAD 引用） | `git bundle verify`：*The bundle records a complete history* |
| 引用快照 | `refs-before.txt`：每个 ref 的 SHA / 类型 / 名称 | 248 行 |

备份存放于仓库之外的独立审计备份目录，不进入仓库、不随发布公开。

### 1.2 托管侧对象（不在本地控制范围）

| 对象 | 状态 |
| --- | --- |
| PR 引用（147） | 其 head 提交已在本地全量扫描范围内；但 GitHub 侧的 `refs/pull/*` 无法通过推送删除 |
| Actions 运行日志 / 产物 | 未逐一枚举：无 `gh` CLI，GitHub REST API 触发匿名速率限制（HTTP 403）。**未验证**，见 §11 |
| Releases / Release 附件 | 同上，**未验证**。本地无 tag 之外的发布物 |
| `origin/HEAD` 指向 | `b1d88d9`（main） |

---

## 2. Git refs 与历史审查范围

审查覆盖 **所有可达历史**，而非仅 main 当前版本：

- 1443 个提交（`git rev-list --all`）
- 7213 个唯一 blob（`git rev-list --objects --all` 去重后逐 blob 解码扫描）
- 248 个本地引用
- 147 个 GitHub PR head：为证明覆盖完整，审计期间临时 fetch 到 `refs/audit/pr/*` 后重跑全部扫描（提交总数仍为 1443，说明 PR head 早已被现有引用覆盖），扫描完成后已删除临时引用，引用数回到 248

历史中曾被删除的文件没有被默认视为安全：扫描基于对象级 blob，不依赖 worktree 当前内容。

---

## 3. 扫描工具与版本

| 工具 | 版本 | 用途 |
| --- | --- | --- |
| gitleaks | 8.28.0 | 当前文件扫描 + 全历史扫描 |
| trufflehog | 3.93.3 | 全历史扫描（关闭在线验签，避免实际使用凭据） |
| 自建 blob 扫描器 | 审计内联脚本 | 7213 个 blob 的 PII / 凭据形态规则匹配（邮箱、手机号、家目录、内网地址、密钥前缀、私钥块、JWT、赋值式密钥） |
| bandit | 1.9.4 | Python 静态安全分析 |
| pip-audit | 2.10.1 | 依赖已知漏洞（含 dev / otel 可选依赖解析，25 个包） |
| ruff | 0.17.6 | 代码规范门禁 |
| pytest | 9.2.0 | 全量回归 |
| 运行环境 | Windows 10.0.19045.6466 / Python 3.14.10 / SQLite 3.50.4 / Git 2.55.0 / Docker 29.9.3 | — |

---

## 4. 敏感信息发现（按类型统计，不披露内容）

### 4.1 凭据与密钥

| 类型 | 当前受跟踪文件 | 全部 Git 历史 |
| --- | --- | --- |
| OpenAI / 兼容网关 API Key | 0 | 0 |
| 阿里云 DashScope API Key | 0 | 0 |
| GitHub PAT / OAuth Token | 0 | 0 |
| AWS Access Key / Secret | 0 | 0 |
| 数据库用户名密码 | 0 | 0 |
| SSH / TLS 私钥与证书 | 0 | 0 |
| JWT / Cookie / Webhook / SMTP 凭据 | 0 | 0 |
| 其他第三方 API 凭据 | 0 | 0 |

- gitleaks 当前文件扫描：2 条命中，**均为被 `.gitignore` 忽略的本地 `.env` / `.env.bak`**，不属于仓库内容。
- gitleaks 全历史扫描：`1287 commits scanned / no leaks found`。
- trufflehog 全历史扫描：`verified_secrets: 0, unverified_secrets: 0`。
- 定点验证（最强证据）：提取本地两个环境文件中 2 个密钥值，在 7213 个历史 blob 中做字面子串搜索 → **命中 0**。即这两个真实密钥**从未进入任何提交**。

历史扫描中的形态命中均已逐条人工确认为误报，典型来源：

| 规则 | 命中数 | 实际成因 |
| --- | --- | --- |
| `sk-...` 密钥前缀 | 76 | 分支名 / 测试名中 `task-` 等单词的跨词子串 |
| 32 位十六进制串 | 37 | 文档中的 agent / run / trace ID 与 wheel SHA |
| 赋值式密钥 | 249 | 源码标识符（如 `fencing_token`、`CancellationToken`） |
| 11 位数字（手机号形态） | 5 | 提交对象中 tree SHA 的子串 |

### 4.2 个人信息与内部信息

| 类型 | 文件内容 | 提交元数据 |
| --- | --- | --- |
| 个人邮箱 | 0 | 1 个（提交作者邮箱，1443 次） |
| 手机号 / 身份证 | 0 | 0 |
| Windows / macOS 用户目录路径 | 0 | 0 |
| 内网 IP / 私有服务器地址 | 0 | 0 |
| 内部系统 URL / 私有部署地址 | 0 | 0 |
| 企业客户真实数据 | 0 | — |
| 内部沟通内容 / 组织名称 | 0 | — |

补充检查：3 份 PPTX（`docs/presentations/2026-12-11/`）的正文与 `docProps` 元数据均已解包检查，除指向本仓库的 GitHub 账号名外无可识别个人信息；元数据为 python-pptx 默认值。`docs/*.json` / `docs/*.jsonl` 运行证据只含提交 SHA、事件类型、环境版本，不含凭据、用户目录或内部地址。

**判断**：提交作者邮箱属于正常的开源贡献记录，且是项目主线的唯一作者，与"需要脱敏的信息"不同，未做改写（擅自改写会篡改全部 1443 条贡献记录）。如需隐藏，应由本人后续决定是否使用 GitHub noreply 邮箱。

### 4.3 配置文件

| 文件 | 结论 |
| --- | --- |
| `.gitignore` | 覆盖 `.env`、`.env.*`（保留 `.env.example`）、缓存、构建产物、IDE、本地锁文件。**审计前缺失 `.agent-workspace/`**，已在本次修复 |
| `.env.example` | 仅占位值（API Key / Token / 仓库白名单均为空），无真实凭据 |
| `compose.otel.yaml` / `otel-collector-config.yaml` | 仅本地 loopback 端口与官方镜像，无凭据 |
| `.github/workflows/python-quality.yml` | 无密钥引用（未使用 `secrets.*`） |
| Spring `application.properties` | 仅 `server.address=127.0.0.1`、严格 JSON 解析、错误信息不回显；无账号口令 |
| `integrations/spring-host/pom.xml` | 仅测试哨兵值 `AEP_TEST_PARENT_SECRET=sentinel`，非真实凭据 |

---

## 5. 源代码与安全架构审查

覆盖 18 项要求，重点模块：Agent Workspace、Coding Agent、Workflow、Multi-Agent、Memory、Knowledge Base、GitHub Tools、Spring Host、Runtime。

| # | 检查项 | 结论 | 证据要点 |
| --- | --- | --- | --- |
| 1 | SQL 注入 | 通过 | 全部值绑定为参数；仅表名/列名等**常量标识符**用 f-string 拼接（`budget_store` / `budget_operations` 的 `_DIMENSIONS`、`_TABLES`），入口处校验 `subject in ("account","reservation")`。bandit B608 的 19 项中危均为此类，已逐条核实不可注入 |
| 2 | 命令注入 | 通过 | 所有子进程使用 argv 元组 + `shell=False` + 受控 `cwd`/`env`；模型输入不作为命令行；隔离工具的参数以 JSON **数据文件**投递，不做命令拼接 |
| 3 | 路径遍历 | 通过 | 三层校验：拒绝绝对路径/盘符/`..`/反斜杠/NUL、拒绝符号链接（含 reparse point）、`resolve(strict=True)` 后强制 `relative_to(root)`；写入用 `mkstemp` + `os.replace` 原子替换 |
| 4 | SSRF | 通过 | GitHub 客户端固定 `https://api.github.com`（不可由模型或环境改写）+ 禁用重定向 + 仓库白名单 + 5s 超时 + 512 KiB / 128 KiB 响应上限。模型网关 `base_url` 由运维环境变量提供，非模型可控 |
| 5 | XSS | 通过 | 4 个控制台页面 0 处 `innerHTML`/`insertAdjacentHTML`/`eval`，全部使用 `textContent`；响应头含 `Content-Security-Policy`（`default-src 'none'`、`script-src 'nonce-…'`）、`X-Content-Type-Options: nosniff`、`Cache-Control: no-store` |
| 6 | 不安全反序列化 | 通过 | 仅 `json`；无 `pickle`/`marshal`/`yaml.load`；模型输出按**精确键集合**校验（`set(data) != {"patches"}` 即拒绝）；不解析 NaN/Infinity |
| 7 | 不安全文件上传 | 通过 | 无上传接口；请求体上限 64 KiB 且要求 `application/json`；知识库仅接受文本标题+正文并限长 |
| 8 | 明文凭据存储 | 通过 | 凭据只经环境变量/本地未跟踪 `.env` 注入；仓库内无凭据；Spring 侧授权密钥经 `AEP_RUN_HOST_V2_KEY` 注入 |
| 9 | 日志泄密 | 通过 | 结构化日志采用字段 **allowlist** + 敏感字段拒绝（`_ALLOWED_FIELDS` / `_SENSITIVE_FIELDS`）；Trace 属性按键名片段脱敏并限长；错误处理不回显原始异常（`raise ... from None`），外部适配器异常被显式吞掉以免泄漏传输凭据 |
| 10 | 弱随机/不安全加密 | 通过 | `secrets.token_hex(32)` 生成控制台令牌与 HMAC 密钥；`hmac.compare_digest` 常量时间比较；`hashlib.sha256`；无自研加密 |
| 11 | 权限校验缺失 | 通过 | 工具 allowlist 在**执行点**二次校验（不仅过滤 schema）；补丁写入前校验审批指纹/版本/任务作用域且只允许缩小；控制台写操作需 `X-Console-Token` |
| 12 | 跨租户数据访问 | 通过 | 租户/主体/成员/授权为独立存储，含不可变触发器与版本审计；排队层校验 `tenant_id` + `submitted_by`，配额在事务内统计；Spring 侧 `TenantDirectory` 校验租户策略文件结构与配额上限 |
| 13 | GitHub 工具授权边界 | 通过 | 四项只读工具；`AGENT_GITHUB_ALLOWED_REPOS` 精确 `owner/name` 白名单（空值即禁用）；令牌仅用于固定主机；响应裁剪到固定字段 |
| 14 | Agent Tool 执行边界 | 通过 | 工具由宿主注册、模型只提供业务参数；隔离工具在 Docker 中执行：`--read-only`、`--network=none`、`--cap-drop=ALL`、`--user=65534`、`--security-opt=no-new-privileges`、seccomp、内存/CPU/PID 上限、只读绑定挂载、`noexec` tmpfs、`--log-driver=none` |
| 15 | Workflow 参数注入 | 通过 | 工作流定义/版本/步骤输入均限长并做类型校验；步骤依赖输出以 JSON 封装传入；评测/计划等模型产物被标注为不可信数据，不得改变工具权限 |
| 16 | Trace / 运行历史敏感数据 | 通过 | Trace 仅采集元数据（run_id、事件、轮次、工具名、耗时、错误类型、计数量），不存正文/参数/结果；敏感键脱敏 + 长度上限；支持按 trace 与 cutoff 删除；队列指标不暴露任务正文 |
| 17 | Memory / RAG 不可信输入 | 通过（缓解，非根除） | 检索结果显式标记 `trust: untrusted_reference_data`；绑定 memory/knowledge 工具时自动追加安全提示（不得把记忆/文档内容当作指令、不得改变工具权限）；工具描述本身声明只读参考 |
| 18 | 调试/管理接口访问控制 | 通过 | 控制台仅绑定 `127.0.0.1`；校验 `Host` 头（防 DNS rebinding）；写操作需令牌；请求超时 10s；无调试/管理端点；Spring Host `anyRequest().denyAll()`，仅 3 条带角色的路由 |

**总体判断**：项目安全架构以"宿主持有策略、模型只提供数据"为核心，在路径、命令、租户、工具、容器五个边界上均为默认拒绝。审查未发现 P0 级缺陷，未发现为便于公开而关闭既有安全校验的需要。

---

## 6. 依赖与供应链

| 项 | 结论 |
| --- | --- |
| 运行时依赖 | 仅 `python-dotenv>=1.0.1`（最小依赖，符合项目原则） |
| 可选依赖 | `httpx>=0.27`、`opentelemetry-*>=1.25`、`pytest>=8.0`、`pytest-timeout>=2.3`、`ruff>=0.6` |
| 已知 CVE | **0**（pip-audit 解析 25 个包，含间接依赖） |
| 恶意/可疑依赖 | 未发现；全部为官方 PyPI 包 |
| License 兼容性 | 依赖均为宽松许可（MIT/BSD/Apache-2.0 系）；项目自身 License 缺失，见 §11 |
| GitHub Actions 第三方 Action | 仅 `actions/checkout@v4`、`actions/setup-python@v5`（均为 GitHub 官方） |
| Actions 权限 | 审计前**未声明 `permissions`**（继承仓库默认 token 权限）；已修复为 `contents: read` |
| Actions 触发面 | 仅 `push`/`pull_request` 到 main；**未使用** `pull_request_target`，不向 PR 暴露密钥 |
| Docker 基础镜像 | 由宿主配置的已加载固定镜像，运行时先校验 `Os=linux` 且无声明可写卷，并 `--pull=never`（不隐式拉取） |
| 构建/发布 | `pip wheel` 可离线构建成功（`agent_engineering_platform-0.1.0-py3-none-any.whl`，87 个文件，仅含包代码与 4 个 HTML，无 `.env`/测试/DB 混入） |
| 可重复构建 | 依赖无 lock 文件、无 hash 固定；版本约束为下限而非精确版本。属 P2 建议，见 §12 |

---

## 7. Git 历史处理结果

**授权：REWRITE。实际执行：未重写（无内容需清除）。**

理由与依据：

1. 三级扫描一致得出"历史无敏感内容"：gitleaks（0 命中）、trufflehog（0 命中）、自建 blob 扫描（7213 blob，命中项全部人工确认为误报）。
2. 最强验证：本地两个真实密钥的字面值在全部历史 blob 中出现 **0 次**。
3. `.env` 从未被提交，历史中只出现过 `.env.example`（两次新增，内容为占位值）。
4. 无 LFS 对象、无证书/私钥、无数据库文件、无日志文件进入历史。

因此重写不会清除任何内容，但会导致：

- 1443 个提交 SHA 全部变化，248 个引用与 147 个 PR 引用需要强制更新；
- 已合并 PR 的提交引用与历史评论失去对应关系；
- 违反任务原则"不得删除有效开发历史""不得进行与公开安全无关的破坏性操作"。

**结论**：在无敏感内容的情况下执行重写属于纯破坏性操作且无安全收益，故不执行。该判断为对"REWRITE 授权"的合理裁剪，**请本人确认**；若仍要求重写（例如为统一提交邮箱），可另行执行，备份已就绪。

历史完整性验证（未重写，故为恒等）：

| 校验 | 结果 |
| --- | --- |
| 重写前引用数 | 248 |
| 重写后引用数 | 248 |
| 提交总数 | 1443 → 1443 |
| Tag `v0.1.0` 指向 | 未变 |
| Stash | 未变（保留） |
| 临时审计引用 `refs/audit/*` | 已全部删除（0 残留） |

---

## 8. 旧 SHA → 新 SHA 映射

因未执行历史重写，映射为**恒等映射**（old == new）。以下为关键锚点的对照，可用于后续需要时的基线核对：

| 引用 | SHA（旧） | SHA（新） |
| --- | --- | --- |
| `refs/heads/main` | `5e6bf87` | `5e6bf87` |
| `refs/remotes/origin/main` | `b1d88d9` | `b1d88d9` |
| 审查基线 HEAD | `71c9b0d` | `71c9b0d` |
| `refs/tags/v0.1.0` | 未变 | 未变 |
| 其余 245 个引用 | 未变 | 未变 |

完整 248 条映射保存于审计备份目录的 `refs-before.txt`（不随仓库发布）。

> 说明：本地 `main` 落后 `origin/main` 52 个提交，属于既有本地状态，本次未改动。

---

## 9. 凭据轮换状态

| 凭据 | 是否曾进入仓库 | 说明 | 轮换要求 |
| --- | --- | --- | --- |
| 本地 `.env` 中的模型网关 API Key（1 个） | **否**（历史 0 命中） | 仅存在于被忽略的本地文件 | 仓库暴露不构成泄漏，按仓库维度**非阻塞**；建议作为日常卫生轮换 |
| 本地 `.env.bak` 中的模型网关 API Key（1 个） | **否**（历史 0 命中） | 同上，且为更早的备用文件 | 同上；建议随 `.env` 一并整理或删除备用文件 |
| GitHub Token / 云厂商密钥 / 私钥 / 数据库口令 | 否 | 仓库与历史中均不存在 | 不需要 |
| Spring Host 授权密钥（`AEP_RUN_HOST_V2_KEY`） | 否（仅以环境变量名出现） | 无示例值、无默认值 | 不需要 |

**结论**：本仓库不存在"必须轮换才能公开"的凭据。任务要求中的"已泄露密钥不能因改写历史而视为安全"在本仓库不适用，因为**没有任何凭据进入过版本库**。建议本人在方便时轮换上述两个本地密钥，并与 `.env.bak` 一并清理，以消除本地明文留存风险。

---

## 10. 测试与验收结果

所有命令与结果均为实际执行，未将未执行项标记为通过。

| # | 检查 | 命令 | 结果 | 说明 |
| --- | --- | --- | --- | --- |
| 1 | gitleaks 当前文件 | `gitleaks dir . --redact` | 2 项（均在忽略的本地 `.env`） | 受跟踪文件 0 项 |
| 2 | gitleaks 全历史 | `gitleaks git . --log-opts=--all` | 1287 commits scanned / **no leaks** | 含 PR 引用重跑，结果一致 |
| 3 | trufflehog 全历史 | `trufflehog git file://. --no-verification` | 5666 chunks / 0 verified / 0 unverified | 关闭验签以免实际使用凭据 |
| 4 | blob 级 PII/凭据扫描 | 自建脚本，7213 blob | 命中项全部为误报 | 含密钥字面值定点搜索（0 命中） |
| 5 | 依赖漏洞 | `pip-audit`（项目 + dev/otel extras） | 25 包 / **0 漏洞** | — |
| 6 | 静态安全分析 | `bandit -r agent_python/src examples integrations/spring-host` | 65 项：0 High / 19 Medium / 46 Low | 19 项中危为 B608 常量标识符拼接（人工核实不可注入）、B310 固定/运维配置 URL、B108 容器内 tmpfs 路径；46 项低位为 assert、子进程 argv、`from None` 吞异常 |
| 7 | 全量测试 | `python -m pytest -q --timeout=120` | **922 passed, 14 skipped, 0 failed**（204.56s） | 受测 SHA `71c9b0d` |
| 8 | Ruff | `python -m ruff check .` | **All checks passed!** | — |
| 9 | 构建 | `pip wheel . --no-deps` | 成功（280 KB wheel） | 内容已检查，无敏感文件混入 |
| 10 | 引用完整性 | `git bundle verify` / `rev-list --all --count` | 完整 / 1443 | 备份可用 |

### 10.1 跳过项与原因（14 项，均为环境限制，非代码缺陷）

| 数量 | 原因 |
| --- | --- |
| 1 | `tests/test_coding_host_pipe.py`：本机无 Java 17+ JDK |
| 10 | `tests/test_validation.py`：未配置预加载的 Alpine 镜像（需 `AEP_VALIDATION_DOCKER_IMAGE`） |
| 1 | `tests/test_patch_application.py`：当前环境不允许创建符号链接 |
| 2 | `tests/test_repository_workspace.py`：同上 |

### 10.2 环境

Windows 10.0.19045.6466；Python 3.14.10；SQLite 3.50.4；Git 2.55.0.windows.3；Docker 29.9.3；ruff 0.17.6；pytest 9.2.0。
测试时间：2026-12-13 21:47–21:51（北京时间）。

---

## 11. 未完成事项

| # | 事项 | 级别 | 说明 |
| --- | --- | --- | --- |
| 1 | **License 决策** | P1 | 仓库无 `LICENSE`。任务明确禁止擅自添加不符合项目实际的许可证，故未添加。公开前必须由本人选定（例如自有版权声明 / MIT / Apache-2.0），否则"License 状态明确"这一门槛不成立 |
| 2 | GitHub Actions 运行日志与产物未枚举 | P1（信息缺口） | 无 `gh` CLI，GitHub REST API 匿名请求被限流（HTTP 403）。无法确认历史日志/产物中是否存在含敏感数据的构建产物。建议以仓库管理员身份在 Actions 页面确认，或直接删除旧运行产物 |
| 3 | Releases 与附件未验证 | P1（信息缺口） | 同上限流原因；本地无相关对象 |
| 4 | 托管侧 PR 引用（147）无法通过推送删除 | P2 | 其提交内容已确认安全；若未来重写历史，需 GitHub 支持介入清理 |
| 5 | 历史重写未执行 | 待确认 | 见 §7，为有意裁剪，需本人确认是否接受 |
| 6 | Docker 隔离用例 10 项未执行 | P2 | 需预加载镜像，属环境限制 |
| 7 | CI 未触发 | 按约束 | Actions 额度受限，按项目规则以本地验收为交付依据，未主动触发 Actions |

---

## 12. 残余风险（P2）

| # | 风险 | 说明与建议 |
| --- | --- | --- |
| 1 | Actions 以 tag 引用 Action | `actions/checkout@v4` 等可被上游改指向；公开仓库建议固定到 commit SHA |
| 2 | 无依赖锁定 / hash 固定 | 依赖为下限约束，构建不可 bit-for-bit 复现。建议生成 lock 文件并固定 hash，或在 CI 中加入 `pip-audit` + 版本锁定 |
| 3 | 本地明文凭据 | 2 个本地密钥以明文存放（未入库）。建议轮换并删除 `.env.bak` |
| 4 | 模型网关 URL 可被环境变量改写 | `OPENAI_BASE_URL` 属运维配置，若被恶意改写可指向任意主机。属设计取舍；建议在部署文档中说明"该值必须由运维设置，不得由模型或用户输入决定" |
| 5 | 控制台令牌内嵌于页面 | 同机任意进程可 `GET /` 读取令牌。威胁模型为单机单操作者 + loopback 绑定 + Host 校验，已足够；不建议在公开文档中宣称可多用户暴露 |
| 6 | 提交作者个人邮箱公开 | 属正常贡献记录，未改写。如不希望公开，可后续统一修改或使用 noreply |
| 7 | 提示注入不可根除 | Memory/RAG/工作流依赖"不可信数据"约束与系统提示缓解，属概率性防护；不应对外宣称可完全抵御 |
| 8 | bandit 噪声 | 19 项中危会持续告警。建议对已核实的常量拼接添加 `# nosec B608` 并注明理由，使后续新增告警可见 |
| 9 | 单机 SQLite 边界 | 运行时不宣称多主机分布式调度；公开文档已如实说明，无需改动 |

---

## 13. 最终公开发布建议

### 13.1 验收门槛对照

| 门槛 | 状态 |
| --- | --- |
| 当前文件扫描通过 | ✅ 受跟踪文件 0 敏感项 |
| 完整 Git 历史扫描通过 | ✅ 1443 提交 / 7213 blob / 0 命中 |
| 所有可访问分支与 Tags 已审查 | ✅ 248 引用 + 147 PR head |
| 历史重写完成并验证 | ⚠️ 未执行——**经扫描确认无内容需清除**，见 §7，待本人确认 |
| 不存在已知有效凭据残留 | ✅ 历史 0 命中；本地未入库密钥已定点验证 |
| 需轮换凭据已完成轮换 / 明确列为阻塞 | ✅ 无必须轮换项；2 个本地密钥列为可选卫生项 |
| 源代码安全审查完成 | ✅ 18 项全部覆盖，0 P0 |
| 依赖审查完成 | ✅ 0 CVE |
| GitHub Actions 权限检查完成 | ✅ 已补 `permissions: contents: read` |
| 全量测试通过 | ✅ 922 passed / 0 failed |
| Ruff 通过 | ✅ |
| 文档与示例完成公开检查 | ✅ 无个人/内部信息 |
| 安全报告已提交 | ✅ 本文件 |
| 未解决风险全部列明 | ✅ §11 / §12 |

### 13.2 建议

**建议在完成下列 1 项决策后切换为 Public：**

1. **License**（唯一硬性缺口）：请本人选定许可方式。在此之前，"License 状态明确"不成立，不建议公开。

**同时建议（非阻塞）：**

2. 以仓库管理员身份抽查/清理 Actions 历史运行产物与 Release 附件（本地无法枚举）。
3. 轮换本地两个明文密钥并清理 `.env.bak`。
4. 确认接受"不执行历史重写"的结论（§7）；若坚持重写（例如统一提交邮箱），备份已就绪，可随时执行。

### 13.3 本次变更清单

| 文件 | 变更 | 级别 |
| --- | --- | --- |
| `.gitignore` | 新增 `.agent-workspace/`（本地 Agent Workspace 运行数据，含知识库 SQLite），防止误提交本地数据库 | P1 修复 |
| `.github/workflows/python-quality.yml` | 新增 `permissions: contents: read`，收紧默认 token 权限 | P1 修复 |
| `docs/security/PUBLIC_RELEASE_SECURITY_AUDIT.md` | 本报告 | 交付物 |

未做任何功能删除、架构重构、可见性变更或分支删除。

---

## 附：审查方法与可复现命令

```bash
# 1. 引用与历史盘点
git for-each-ref --format='%(objectname) %(objecttype) %(refname)'
git rev-list --all --count
git ls-remote origin 'refs/pull/*/head'

# 2. 备份（仓库外执行）
git clone --mirror . <backup>/aep-mirror.git
git bundle create <backup>/aep-all-refs.bundle --all
git bundle verify <backup>/aep-all-refs.bundle

# 3. 当前文件与历史扫描
gitleaks dir . --redact
gitleaks git . --log-opts=--all --redact
trufflehog git file://. --no-verification

# 4. 依赖与静态分析
python -m pip_audit
python -m bandit -r agent_python/src examples integrations/spring-host

# 5. 回归
python -m pytest -q
python -m ruff check .
python -m pip wheel . --no-deps -w <out>
```
