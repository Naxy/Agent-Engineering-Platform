# Phase 10.4 · 沙箱容器崩溃回收

为需要回收的容器配置 `ContainerValidationPolicy.recovery_directory`。
此设置同时适用于 Coding Agent 验证和通用容器命令工具。目录必须预先存在，位于
Docker 宿主的本地文件系统，由可信服务账号管理。执行进程和独立回收进程使用
同一目录，以及同一个本地 Docker 引擎。

```powershell
$state = (Resolve-Path 'data/sandbox-recovery').Path
$docker = (Get-Command docker).Source
python -m agent_engineering.sandbox_recovery --directory $state --docker $docker --watch 15
```

由宿主服务管理器独立启动并监控回收进程。省略 `--watch` 可执行一次检查。
此命令输出移除、活跃及失败计数。单次检查发现失败时退出码为 1。

容器启动前，执行器持有该次尝试对应的本机操作系统锁。回收器只扫描带有匹配
范围和尝试标签的容器，持锁的候选会保留。确认锁空闲后，回收器再次核对 Docker
身份并按完整 ID 删除。宿主进程崩溃会释放锁。多个回收进程也通过同一组锁协调。
保留锁文件可以避免文件删除和重新打开之间的竞态。

回收尝试的开始和结果写入目录下的 `audit.sqlite`。审计包含容器 ID、名称、
尝试标识、动作及时间。只有开始记录的条目表示回收进程未确认最终结果，应结合
容器状态核对。失败的删除可由后续扫描重试。

启用配置前创建的旧容器和未登记的旧输入目录仍需人工核对。回收后，原运行按既有
检查点或执行账本恢复或进入人工审查。

## Phase 10.5 生命周期

执行器和独立回收进程使用同一个受信任的本机状态目录。只授予运行账号和回收账号
该目录的写权限。配置恢复后，执行器在写入临时输入或调用 Docker 前先登记尝试。
回收器确认容器已不存在后，在尝试锁内核对目录归属及文件系统身份。遇到替换目录、
符号链接、Windows 重解析点或未知清理结果时会保留现场和审计。

```powershell
python -m agent_engineering.sandbox_recovery --directory <path> --audit health --stale-after 60
python -m agent_engineering.sandbox_recovery --directory <path> --audit summary
python -m agent_engineering.sandbox_recovery --directory <path> --audit list --after 0 --limit 50
```

监控应检查回收实例的最后一次成功扫描及待处理积压。审计查询省略租户、输入和凭证，
可用于本机排障。当前不自动清除审计数据；应监控状态目录容量，并保留未解决条目的证据。
