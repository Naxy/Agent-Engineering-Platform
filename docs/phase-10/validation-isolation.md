# Phase 10.1 · Coding Agent 验证隔离

`ValidationRunner` 可以在本机 Linux Docker 引擎中运行已审批的验证配置。
宿主决定容器镜像、绝对入口命令、参数及可读输入文件。规划和审批沿用已有流程。
设置 `require_isolation=True` 后，任何本地进程验证配置都会被拒绝。

```python
from agent_engineering import (
    ContainerValidationPolicy, ValidationPolicy, ValidationProfile, ValidationRunner,
)

profile = ValidationProfile(
    name="pytest",
    executable="/usr/local/bin/python",
    args=("-B", "-m", "pytest", "-p", "no:cacheprovider", "tests/test_example.py"),
    timeout_seconds=30,
    sandbox=ContainerValidationPolicy(
        docker_executable=docker_path,
        image=approved_image_digest,
        workspace_files=("src/example.py", "tests/test_example.py"),
        memory_mib=256,
        cpu_cores=1.0,
        max_processes=64,
        scratch_mib=32,
    ),
)
runner = ValidationRunner(workspace, ValidationPolicy((profile,), require_isolation=True))
```

镜像使用已在本机存在的 SHA-256 镜像 ID 或摘要引用，并应预装验证工具。
执行期间禁止拉取镜像。后端拒绝声明可写卷的镜像，并检查 Docker 引擎是否
报告内存、交换空间、CPU 配额和进程数限制可用。当前连接 Linux 本地套接字，
Windows 使用 Docker Desktop 的 Linux 引擎。

## 执行边界

- 仅复制声明的普通文件，并检查工作区拒绝规则、文件数和大小。拒绝硬链接和
  工作区策略禁止的路径。容器只挂载该次运行的临时输入副本。
- 容器根文件系统和 `/workspace` 为只读，临时写入使用大小受限的 `/tmp`。
  禁用网络和共享 IPC，以非 root 身份运行，移除 Linux capabilities，
  启用 `no-new-privileges` 和 Docker 内置 seccomp。
- 限制内存、CPU 配额和进程数。复用原有执行和输出上限，并禁用 Docker 持久日志。
  运行超时后按容器 ID 强制清理，清理另有时间上限。
- 宿主 Docker CLI 使用空配置和受限环境。隔离配置拒绝转发宿主环境变量。
  镜像预置的环境由镜像维护者控制。

部署需要可信的本机 Docker 引擎和镜像，每次验证使用独立容器和输入副本。
其他 Agent 工具沿用各自权限。容器共享宿主内核。宿主进程强制退出后，
可使用已配置的独立回收服务停止遗留容器。
[沙箱容器崩溃回收](sandbox-recovery.md)
[Docker 运行参数](https://docs.docker.com/reference/cli/docker/container/run/) · [资源限制](https://docs.docker.com/engine/containers/resource_constraints/)

## 审计与恢复

持久化验证在启动前记录容器名称、镜像和后端。指纹覆盖隔离配置，配置改变后需使用新
操作 ID。清理无法确认时，执行抛出错误并保留待核对操作。通过操作记录中的
`result_json.isolation.container_name` 确认对应容器已停止或清理后，使用现有的中断验证恢复流程。

## 验收

执行下列命令时使用本机已有的可信 Alpine 镜像。测试过程禁止自动拉取镜像。

```powershell
$env:AEP_VALIDATION_DOCKER_IMAGE = docker image inspect alpine:3.20 --format '{{.Id}}'
python -m pytest -q tests/test_validation.py tests/test_coding_run_validation_executor.py
python -m pytest -q
python -m ruff check .
```
