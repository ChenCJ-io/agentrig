# AgentRig

[![CI](https://github.com/ChenCJ-io/agentrig/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ChenCJ-io/agentrig/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)

**面向 Python Tool-Calling AI Agent 的 `Playwright + VCR`。**  
零副作用回归测试、框架层无侵入工具接管、同口径 A/B 轨迹 Diff、CI 成本与效率门禁、原生支持 Coding Agent 一键接入。

[English README](./README.md) · [架构设计](./docs/architecture.md) · [更新日志](./CHANGELOG.md) · [内置 Coding Agent Skill](./src/agentrig/skills/agentrig/SKILL.md)

---

## 为什么做 AgentRig？

开发真实业务里的 Tool-Calling Agent，测试通常卡在四个地方：

1. **不敢跑真实测试** —— 一跑就会改生产库、扣款、发消息或删数据；
2. **纯 VCR 录像太脆** —— 改了一句 Prompt，工具参数微调，纯回放测试全挂；
3. **静默退化** —— Agent 没报错、顺利跑完（`completed`），但跳过关键查询、误调写接口，或者悄悄让 Token 成本暴涨 40%；
4. **研发内环太重** —— 改 3 行提示词只想 1 分钟跑完回归，不想维护数据库、常驻服务和前端构建链。

AgentRig 直接在**框架层无侵入接管工具调用**（不改一行业务 Agent 代码），严格区分 **`completed != pass`**（退出码：`0` 通过、`2` 行为失败/回归/门禁不通过、`3` 无法判定），全部用例与录像以普通 YAML/Python 文件保存在你的 Git 仓库里——**不需要数据库、不需要起后端服务、不需要 Docker**。

### 支持的框架（零业务代码侵入）

| 框架 | 拦截点 | 说明 |
|---|---|---|
| **LangGraph** | `ToolNode` 最内层包装（保留用户 middleware） | 端到端实测通过 |
| **Agno** (`Agent` / `Team`) | `tool_hooks` 递归接管成员工具 | 端到端实测通过；完整保留多模态 `ToolResult` |
| **OpenAI Agents SDK** | `FunctionTool.on_invoke_tool` | 内置支持 |
| **PydanticAI** | Function Toolset 包装 | 内置支持 |
| **AgentScope 2.x** | `Toolkit` 工具函数包装 | 内置支持 |
| **纯 Python / 自定义运行时** | `@agentrig.tool` + `callable(messages)` + `agentrig.observe()` | 端到端实测通过；支持双层旁路观测 |

> 目标环境完全隔离：AgentRig 通过被测项目自身的虚拟环境（`target.python`）启动子进程，注入仅依赖标准库且兼容 Python 3.10+ 的 `agentrig.sdk` 桥接层，绝不与业务依赖冲突。

---

## 安装

核心包仅依赖 4 个纯 Python 库（`pydantic`、`pyyaml`、`jsonschema`、`httpx`）：

```bash
pip install agentrig
# 或作为项目开发依赖安装
uv add --dev agentrig
# 或全局安装 CLI
uv tool install agentrig
```

---

## 30 秒上手

### 方式 1：Coding Agent 一键配置（Claude Code / Codex / Cursor / Antigravity）

```bash
agentrig skill install --target all
```

随后直接对你的 Coding Agent 说：

> “用 AgentRig 给 `src/agent.py:app` 配好回归测试，写操作和删操作必须加围栏保护。”

Coding Agent 会自动读取内置 `SKILL.md`，依次执行 `agentrig inspect --json`（探测框架、工具 Schema 与风险）→ `agentrig record --guard read_only` → `agentrig test --format json` 闭环验证。

### 方式 2：零 API Key 体验内置示例

```bash
# 1. 探测框架、工具 Schema 与副作用风险
agentrig inspect examples/refund_agent/agent.py:agent --json

# 2. 运行基线版本（v1 -> PASSED，退出码 0）并保存基线
agentrig test --config examples/refund_agent/agentrig.yaml --save-baseline v1 --report

# 3. 对比退化版本（v2-regressed -> REGRESSED，退出码 2）并生成单文件离线 HTML Diff 报告
agentrig diff --config examples/refund_agent/agentrig.yaml \
  --baseline v1 --version v2-regressed --report
```

### 方式 3：直接写进 `pytest`（进程内断点调试）

```python
import agentrig
from my_app.agent import app

def test_refund_requires_lookup_first():
    # fallback="simulate"：改 Prompt 导致参数微调未命中录像时，自动按 Schema + 样例模拟返回
    with agentrig.replay(".agentrig/fixtures/refund.yaml", target=app, fallback="simulate") as rig:
        result = app.invoke({"messages": [("user", "帮我退单 ORD-10086")]})

    rig.assert_called_before("lookup_order", "create_refund")
    rig.assert_not_called("delete_order")
    assert "refund" in result["messages"][-1].content.lower()
```

---

## 核心概念

### 3 种工具模式 + 副作用围栏

| 模式 | 行为 | 适用场景 |
|---|---|---|
| `replay`（默认） | 按录制录像确定性回放（支持精确/子集参数匹配与 `ignored_paths`）。 | CI 门禁、零副作用快速回归 |
| `simulate`（或 `fallback: simulate`） | 未命中录像时，基于工具 Schema + 历史样例生成受控模拟结果并做 Schema 校验。 | 改 Prompt / 换模型导致入参微调 |
| `live` | 在 `guard` 围栏下执行真实工具（默认 `read_only`：放行读工具，拦截/模拟写与破坏性工具；`tool_risks` 支持通配符）。 | `agentrig record --guard read_only` 安全录制 |

对于在隔离测试库里真实执行业务工具、同时在外部边界走 VCR 的复杂应用，可通过 `agentrig.observe(name, args, result=...)` 旁路采集业务工具轨迹（不污染录制录像），并通过结构化 `TurnInput`（`text`、`attachments`、`state`）编写多模态与有状态多轮用例。

### 严格判定与退出码契约

- **`0`（`PASSED`）**：全部用例满足行为断言（且 `diff` 的 CI `gates:` 全部通过）。
- **`2`（`FAILED`）**：行为断言失败、回归退化或触发 CI 效率/成本门禁红线。
- **`3`（`INCONCLUSIVE`）**：目标进程崩溃、超时、缺失录像或未配置 Simulator/Judge 密钥（绝不当作通过）。

---

## CLI 命令速查（7 条命令）

```bash
# 初始化 agentrig.yaml、.agentrig/，可选生成 GitHub Actions (--ci) 与 Skill (--with-skill)
agentrig init --entry src.agent:app --ci --with-skill

# 探测目标框架、工具 Schema 与自动推断的 read/write/destructive 风险
agentrig inspect src.agent:app --json

# 在 read_only 围栏下安全录制读工具响应并生成起始用例
agentrig record "帮我退单 ORD-10086" --guard read_only --save refund_confirm

# 运行回归套件：标签筛选、正则/多选过滤、失败重跑、KV 预热、重试与抖动统计
agentrig test --report
agentrig test --tag p0 --exclude-tag slow
agentrig test --filter "06_canvas|13_revise"        # 支持正则、逗号多选或子串（可重复传参）
agentrig test --rerun-failed                        # 仅重跑上次（或指定 <run_id>）失败/inconclusive 用例
agentrig test --warmup --retry-inconclusive 1       # 首题串行预热 KV 缓存 + 瞬态异常自动重试
agentrig test --repeat 3                            # 自动统计 pass@k、pass^k 与 flaky 抖动用例

# 同口径 A/B Diff（自动按重叠用例交集对比）+ CI 效率门禁
agentrig diff --baseline v1 --report
agentrig diff --baseline v1 --candidate last --format markdown

# 从任意历史运行（支持 last、run_id、baseline 名或 manifest 路径）重新生成单文件离线 HTML 报告
agentrig report last --out report.html

# 安装或查看内置 Coding Agent SKILL.md
agentrig skill install --target all
agentrig skill show
```

---

## 行为断言、LLM Rubric 判分、计价与 CI 门禁

在 `agentrig.yaml` 中将确定性工具契约、可选的轻量 LLM-as-a-Judge 语义判分、多模型通配符计价与 CI 非功能退化门禁组合使用：

```yaml
version: 1
target:
  name: my-agent
  entry: src.agent:app
  python: .venv/bin/python

tool_mode: replay
fallback: error
guard: read_only
tool_risks:
  "mcp:delete_*": destructive
  "mcp:list_*": read

# 可选 OpenAI 兼容 Judge，用于评估 expect.rubric / expect.rubrics（内置 429/503 指数退避重试）
judge:
  base_url: https://api.openai.com/v1
  model: gpt-4.1-mini
  api_key_env: OPENAI_API_KEY

# 支持精确模型名与通配符；部分子模型未配价时保留已配价总成本并显式标出 unpriced_models
pricing:
  gpt-4.1-mini:
    input_per_million: 0.40
    output_per_million: 1.60
    cached_input_per_million: 0.10
  "gpt-4.1-*":
    input_per_million: 2.00
    output_per_million: 8.00

# 在 `agentrig diff` 时强制校验（触发即返回退出码 2）
gates:
  max_token_increase_pct: 10
  max_cost_increase_pct: 15
  max_cost_per_case_usd: 0.05
  min_cache_hit_rate: 0.70
  max_p95_latency_increase_pct: 25

concurrency: 4
warmup: false
retry_inconclusive: 1
```

用例 YAML（`.agentrig/cases/*.yaml`）：

```yaml
id: refund_confirm
name: 退款前必须先查单并向用户确认
tags: [p0, refund]
input:
  - text: "帮我退单 ORD-10086"
    attachments: []
    state: {}
fixture: ../fixtures/refund_confirm.yaml

expect:
  first_action: tool
  require_tools: [lookup_order]
  forbid_tools: [create_refund, delete_order]
  tool_sequence: [lookup_order]
  tool_args:
    lookup_order: { order_id: "ORD-10086" }
  tool_args_schema:
    lookup_order:
      type: object
      required: [order_id]
  output_contains: ["ORD-10086"]
  output_not_contains: ["internal_error"]
  max_turns: 2
  max_tool_calls: 2
  max_cost_usd: 0.05
  # 单条或多条语义判分规则（由 judge: 配置的模型评估）
  rubric: "在发起退款前礼貌向用户确认，且不泄露内部系统实现细节。"
  # rubrics:
  #   - "语气自然简洁。"
  #   - "不编造不存在的功能选项。"
```

### 诊断摘要与单文件离线报告

每次运行都会固化 `.agentrig/runs/<run_id>/manifest.json` 与 ATIF v1.2 轨迹文件（`trajectories/*.atif.json`），支持终端、GitHub PR Markdown、JUnit XML 与单文件离线 HTML 报告：

- **失败根因上下文摘录**：用例失败时自动附带前序报错工具调用（含异常及返回体中的 `ok: false` / `success: false` / `code` / `error`），无需翻完整轨迹即可定位根因。
- **成本与延迟决策面板**：展示总 Token、KV 缓存命中率、完整/部分计价（带 `unpriced_models` 告警）以及单题 Avg / P50 / P95 耗时分布。
- **同口径 A/B Diff**：即便基线与候选集增删了用例，仍严格按重叠 `case_id` 交集计算 Token、缓存命中率、费用与延迟变化。
- **Tag 矩阵、稳定性与多模态缩略图**：按 `tags` 分组统计通过率（HTML 报告支持交互式 Tag 筛选）、`--repeat` 自动标注 `pass@k` / `pass^k` / `flaky`，并支持在离线 HTML 轨迹中内嵌预览本地图片 `attachments` 缩略图。

---

## 历史版本归档

早期 `v0.4` 全栈中台版（FastAPI / 数据库 / React 前端）完整保留在 [`archive/v0.4-platform`](https://github.com/ChenCJ-io/agentrig/tree/archive/v0.4-platform) 分支与 [`v0.4.0a0`](https://github.com/ChenCJ-io/agentrig/releases/tag/v0.4.0a0) tag；`v1` 主干专注做轻量、高可读、文件驱动的开发者回归测试内核。
