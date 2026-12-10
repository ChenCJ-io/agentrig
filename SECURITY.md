# Security Policy / 安全策略

AgentRig executes target Python agents, intercepts tool calls, and persists run evidence. Side-effect guard bypasses, secret leakage, unauthorized command/code execution, or HTML/report injection fall within our security boundary.

## Supported versions / 支持版本

| Version | Supported |
|---|---|
| `1.0.x` (`main`) | ✅ |
| `0.4.x` (`archive/v0.4-platform`) | ❌ (archived) |
| `< 0.4` | ❌ |

## Report privately / 私密报告

**不要为安全漏洞创建公开 Issue，也不要在公开日志中附带凭据或业务数据。**

Please do **not** open a public issue for a vulnerability or attach secrets and business data to public logs.

使用 GitHub Private Vulnerability Reporting：

1. 打开仓库的 **Security** 页面；
2. 选择 **Report a vulnerability**；
3. 私密提交报告。

直接入口：[Create a private security advisory](https://github.com/ChenCJ-io/agentrig/security/advisories/new)。

## What to include / 报告内容

- 受影响的版本、commit 和运行环境；
- 漏洞类型与影响范围；
- 最小复现步骤或概念验证；
- 是否涉及真实 Secret、个人信息或业务数据；
- 已知缓解措施和建议修复（如有）。

请使用最小测试数据，不要扩大访问范围、破坏数据或持续访问不属于你的系统。

## Response process / 响应流程

维护者目标是在 72 小时内确认收到报告，然后在私密 Advisory 中沟通复现、严重性、修复和披露时间。修复完成前，请不要公开漏洞细节。

## Security-relevant areas / 重点边界

以下问题应通过私密渠道报告：

- `guard: read_only` / `deny_all` 或 `tool_risks` 副作用围栏绕过；
- `agentrig.yaml` 明文 Secret 拦截绕过、凭据写入报告/轨迹/录像泄露；
- 离线 HTML 报告中的 XSS 注入或任意本地文件读取泄露；
- 子进程 Harness 环境变量隔离或目标加载边界缺陷；
- 运行时核心依赖（`pydantic`、`pyyaml`、`jsonschema`、`httpx`）中对 AgentRig 构成可利用影响的漏洞。

一般使用问题、功能建议和非安全 Bug 请按 [SUPPORT.md](./SUPPORT.md) 处理。
