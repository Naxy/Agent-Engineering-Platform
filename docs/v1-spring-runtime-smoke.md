# M6 · Spring 宿主与 Python Runtime 验收

在随机回环端口启动已构建的 Spring Boot JAR，使用独立 SQLite 数据库和已安装的
Python wheel。脚本通过真实 HTTP 和 Java 到 Python 的管道验证以下场景：

- 匿名提交返回 HTTP 401。认证运行入队后，Worker 执行一次，结果可经 HTTP 取回。
- 已入队且尚未被领取的运行可以取消，模型未被调用。
- 模型请求进行中取消时，HTTP 首先返回 202。Worker 到达安全边界后状态变为 `cancelled`，
  读取结果返回 409。解除固定模型响应的等待后，运行没有发布结果或重新派发。

## 本地复现

准备 JDK、Maven 和 [已安装候选 wheel 的环境](v1-release-smoke.md)。

```powershell
mvn -B -o "-Daep.test.python=$python" -f integrations/spring-host/pom.xml verify
$output = Join-Path $env:TEMP ("aep-spring-smoke-" + [guid]::NewGuid().ToString("N"))
& $python -I examples/spring_runtime_smoke.py --java (Get-Command java).Source --jar integrations/spring-host/target/spring-host-0.1.0.jar --output $output
```

`$python` 指向安装了 wheel 的独立 Python 解释器。Maven 的离线模式需要预先缓存依赖。
运行目录保留 `report.json`、宿主日志和 SQLite 数据库。脚本使用随机本地凭据及固定模型响应，
退出时停止验收进程。生产部署验收独立执行。

## 本地集成候选验收

合并基线为 `40ff61cd3c86a6b9e9d9cdf8f23124abb947677f`，
受测候选为 `6787f5c7b5252e9b613af646f2d012e9962f4226`。
合并基线已包含 #137、#133、#135 和 #132。

[集成执行报告](v1-integrated-candidate-results.json) 同时记录候选 wheel、
Spring JAR 的摘要和两个冒烟结果。75 个包文件与候选源码一致。M5 控制台重启后
读取到原运行，四个客户端提交的八条任务全部完成。M3 修复回放的测试退出码
从 1 变为 0，备份副本中的原 Coding run 完成并提交报告。
Spring 取消测试分别覆盖 Worker 领取前和模型调用进行中。

C2 对最新合并基线的授权专项通过 106 项，使用同一候选 wheel 的 Maven
通过 7 项。M4 演示和 20 项相关专项通过。
四次合并提交均未运行 GitHub Actions 的 push 工作流。

最终候选的 `python -m pytest -q` 通过 867 项，跳过 3 项。运行环境为
Windows 10、Python 3.14.10、SQLite 3.50.4、JBR 25.0.4.1 和 Docker 29.9.3，
配置了本机 Alpine 3.20 镜像。三项均因宿主不允许创建符号链接而跳过。
此前并跑中超时的租约心跳用例在本次全量中通过。Ruff 通过，真实 Docker
校验后无验收容器残留。

此处验收本地集成候选及其复现结果。目标负载、生产配置和部署属于后续验收。

## 本地负载基线

在上面的命令末尾加 `--load-runs 24 --load-clients 4`。使用新的输出目录和
`--load-clients 8` 可对照更高并发。每个客户端一次持有一个任务，从提交到
获得结果后再提交下一个。脚本核对运行 ID 和输入输出对应关系，并检查每个
任务的固定模型调用恰好一次。

报告记录完成数、吞吐、提交耗时和从提交到 HTTP 可读取结果的 P50/P95。
分位数使用最近秩法。可见结果延迟包含 250 毫秒轮询间隔和 Java 到 Python
子进程开销。该场景使用一台 Windows 主机、单个 SQLite 数据库、一个 Worker
和固定的本地模型响应，提供可重复的基线。目标环境阈值需要单独确认。

受测提交为 `a2d7d02f68490824bda44d06249dc6bb5fc1466b`。
两组各提交并完成 24 条任务，固定模型调用均为 24 次。每组在独立的 JVM
与数据库上运行，开始负载前均通过认证提交和取消冒烟。

| 客户端 | 完成 | 吞吐（条/秒） | 提交 P95（秒） | 结果可见 P95（秒） |
| --- | ---: | ---: | ---: | ---: |
| 4 | 24/24 | 1.736 | 1.243 | 2.440 |
| 8 | 24/24 | 2.158 | 2.041 | 3.909 |

8 客户端这组完成得更快，单次请求延迟也更高。这是同机有限样本，
只作为目标环境验证前的对照。见 [负载原始结果](v1-spring-load-results.json)。

异步派发、运行宿主和可信传输专项 37 项通过。带 Java 与 Docker 的全量 pytest
通过 867 项，跳过 3 项。跳过项均因 Windows 不允许创建符号链接。
Ruff 通过，Docker 无验收容器残留。

## M6-E 租户预算端到端验收

新增 `examples/spring_tenant_budget_smoke.py`，将 Spring Basic Auth、宿主租户映射、
可信运行提交、Durable Worker、持久化预算准入/结算和 Spring 只读预算审计串成一条
离线可复现链路。脚本使用固定的离线 Provider 与显式 TokenUsage，不需要真实模型
API Key，也不会产生外部模型调用费用。

该脚本会在独立目录创建租户授权数据库、租户映射和宿主预算配置；通过 Spring
`POST /v1/runs` 提交租户运行，由持有同一 SQLite 数据库的 fenced Worker 执行；
随后通过 Spring 查询运行结果、`GET /v1/budgets` 和 reservation 详情。验收检查
租户根账户的 committed request/token 用量、结算事件、reservation 状态以及账本
account/reservation verification findings，并确认审计响应不泄露 fingerprint 或
provider attempt ID。

```powershell
$output = Join-Path $env:TEMP ("aep-spring-tenant-budget-" + [guid]::NewGuid().ToString("N"))
& $python -I examples/spring_tenant_budget_smoke.py --java (Get-Command java).Source --jar integrations/spring-host/target/spring-host-0.1.0.jar --output $output
```

`$python` 仍须指向安装了候选 wheel 的独立 Python 环境。先按本页前面的命令
运行 Spring Host Maven 验收并构建 JAR。脚本输出和 `report.json` 记录 Git SHA、
JAR SHA-256、运行状态和预算审计结果。该脚本验证的是 Spring + Durable Worker
预算链路，不代表 Agent Console 本身已接入持久化预算；后者仍是独立的产品能力
边界，不能由此冒充完成。