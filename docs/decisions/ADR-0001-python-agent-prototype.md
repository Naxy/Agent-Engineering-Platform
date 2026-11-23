# ADR-0001：使用 Python 构建第一阶段 Agent 原型

- 状态：Accepted
- 日期：2026-11-23

## 背景

项目需要先验证 LLM 消息、Tool Calling 和 Agent Loop 等核心机制，同时保留后续 Java 平台化的空间。

## 决策

- 第一阶段使用 Python 3.11+ 实现 Agent 原理验证与 Worker 原型。
- 平台管理、业务 API 和企业级基础设施后续优先使用 Java / Spring Boot。
- 第一阶段优先使用 Python 标准库，不引入重量级 Agent 框架。
- 通过 LLMProvider Protocol 隔离模型供应商。
- 使用 OpenAI-compatible Chat Completions 作为首个 HTTP 协议适配器。
- 默认通过 Fake Provider 进行自动化测试，真实模型调用作为显式集成测试。

## 后果

优点：
- 核心执行机制透明，便于学习和调试。
- 不依赖特定模型厂商或 Agent 框架。
- 无密钥也能运行核心测试。

限制：
- 当前 Schema 校验和 HTTP 能力是最小实现。
- 生产环境需要补充完整 Schema 校验、流式响应、重试、限流、Tracing 和安全隔离。
