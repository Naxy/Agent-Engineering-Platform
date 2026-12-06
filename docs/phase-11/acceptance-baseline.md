# Phase 11.0 本地验收基线

## 复现

从仓库根目录执行。使用 Python 3.11 虚拟环境、Java 17 或更新版本、Maven，以及 Linux 容器模式的 Docker。预先在本机准备可信 Alpine 3.20 镜像。验证测试使用本地镜像 ID。

```powershell
python -m pip install -e '.[dev,otel]'
$env:AEP_JAVA = (Get-Command java).Source
$env:AEP_VALIDATION_DOCKER_IMAGE = docker image inspect alpine:3.20 --format '{{.Id}}'
if ($LASTEXITCODE -or $env:AEP_VALIDATION_DOCKER_IMAGE -notmatch '^sha256:') {
    throw '本地 Alpine 镜像不可用'
}
python -m pytest -q
python -m ruff check .
mvn -B -f integrations/spring-host/pom.xml verify
python -m pytest -q -rs tests/test_sandbox_recovery.py tests/test_validation.py tests/test_isolated_tools.py
docker ps -a --filter 'label=aep.validation=true' --format '{{.Names}}'
```

验收记录分别检查每个命令的退出状态和跳过原因。Docker 或 Java 因环境条件跳过时，补齐环境后再验收对应能力。已有 Maven 依赖缓存时可用 `-o`。

## GitHub Actions

[Python Quality](../../.github/workflows/python-quality.yml) 在面向 main 的 PR、main 推送时运行 Python 3.11 pytest 和 Ruff，其现有流程未覆盖 Maven 和真实 Docker 验收。仓库允许 Actions，但在 main 基线上的 [Job 145944339809](https://github.com/Naxy/Agent-Engineering-Platform/actions/runs/47605911373/job/145944339809) 因账户付款或额度限制执行了零个步骤。

Jon 已允许 11.0 先采用本地验收。工作流与触发条件保留；草稿 PR 本身仍可能生成 GitHub 运行记录。账单恢复后，在当时最新受审 SHA 验证工作流能实际进入测试步骤并完成。生产验收继续单列 Maven、Docker 与 Windows 检查。

## 2026-12-06 本地实测

受测代码基线 `f90e7a6404961875e0a1ab4b4b56cb385c21f48c`。在独立工作树运行，Python 导入指向该工作树。Windows、Python 3.11.18、SQLite 3.54.1、Ruff 0.17.6、Java 25.0.4.1、Maven 3.9.9、Docker Engine 29.9.3。Alpine 3.20 本地镜像 ID 为 `sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc`。

| 检查 | 通过 | 跳过 | 失败 |
| --- | ---: | ---: | ---: |
| 全量 pytest，130.65 秒 | 691 | 3 | 0 |
| Ruff | 全量通过 | 0 | 0 |
| Maven verify，使用本机缓存和 `-o` | 5 | 0 | 0 |
| Docker 与沙箱专项，23.89 秒 | 36 | 0 | 0 |

全量的 3 项跳过是 Windows 宿主符号链接创建权限，出现在补丁和工作区测试。专项执行了 Windows junction、目录身份替换、真实 Docker 隔离与崩溃恢复。验收后 Docker 未列出带验证标签的容器。
