# AgentRig

**面向 Python Tool-Calling AI Agent 的 `Playwright + VCR`。**  
零副作用回归测试、框架层无侵入工具接管、A/B 轨迹逐步 Diff、原生支持 Coding Agent 一键配置。

[English README](./README.md) · [架构设计](./docs/architecture.md) · [内置 Coding Agent Skill](./src/agentrig/skills/agentrig/SKILL.md)

---

## 为什么做 AgentRig？

开发真实业务里的 Tool-Calling Agent，测试通常卡在三个地方：

1. **不敢跑真实测试** —— 一跑就会查生产库、扣款、发消息或删数据；
2. **纯 VCR 录像太脆** —— 改了一句 Prompt，工具参数微调，纯回放测试全挂；
3. **静默退化** —— Agent 没报错、顺利跑完（`completed`），但跳过关键查询或误调了写接口。

AgentRig 直接在**框架层无侵入接管工具调用**（不改一行业务 Agent 代码），严格区分 **`completed != pass`**（退出码：`0` 通过、`2` 回归失败、`3` 无法判定），全部用例与录像以普通 YAML/Python 文件保存在你的 Git 仓库里——**不需要数据库、不需要起后端服务、不需要 Docker**。

### 支持的框架（零业务代码侵入）

- **LangGraph**（拦截 `ToolNode` 最内层，保留用户 middleware）
- **Agno**（`Agent` 与 `Team` 递归接管 `tool_hooks`）
- **OpenAI Agents SDK**（接管 `FunctionTool.on_invoke_tool`）
- **PydanticAI**（接管 Function Toolset）
- **AgentScope 2.x**（接管 `Toolkit` 工具函数）
- **纯 Python 函数**（`@agentrig.tool` + `callable(messages)`）

---

## 安装

核心包仅依赖 4 个纯 Python 库（`pydantic`、`pyyaml`、`jsonschema`、`httpx`）：

```bash
pip install agentrig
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
```

---

## 核心概念：3 种工具模式

| 模式 | 行为 | 适用场景 |
|---|---|---|
| `replay`（默认） | 按录制录像确定性回放（支持精确/子集匹配与 `ignored_paths`）。 | CI 门禁、零副作用快速回归 |
| `simulate`（或 `fallback: simulate`） | 未命中录像时，基于工具 Schema + 历史样例生成受控模拟结果并做 Schema 校验。 | 改 Prompt / 换模型导致入参微调 |
| `live` | 在 `guard` 围栏下执行真实工具（默认 `read_only`：放行读工具，拦截/模拟写与破坏性工具）。 | `agentrig record --guard read_only` 安全录制 |

---

## 历史版本说明

早期 `v0.4` 全栈中台版（FastAPI / 39 张表 / React 前端）完整归档在 `archive/v0.4-platform` 分支与 `v0.4.0a0` tag；`v1` 主干专注做轻量、高可读、文件驱动的开发者回归测试内核。
