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
mvn -B -o -f integrations/spring-host/pom.xml verify
$output = Join-Path $env:TEMP ("aep-spring-smoke-" + [guid]::NewGuid().ToString("N"))
& $python -I examples/spring_runtime_smoke.py --java (Get-Command java).Source --jar integrations/spring-host/target/spring-host-0.1.0.jar --output $output
```

`$python` 指向安装了 wheel 的独立 Python 解释器。Maven 的离线模式需要预先缓存依赖。
运行目录保留 `report.json`、宿主日志和 SQLite 数据库。脚本使用随机本地凭据及固定模型响应，
退出时停止验收进程。生产部署验收独立执行。
