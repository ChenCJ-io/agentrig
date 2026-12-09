# AgentRig

**Playwright + VCR for Python tool-calling AI agents.**  
Zero-side-effect regression testing, non-invasive framework interception, A/B trajectory diffing, and Coding-Agent-native onboarding.

[中文文档](./README.zh-CN.md) · [Architecture](./docs/architecture.md) · [Bundled Coding Agent Skill](./src/agentrig/skills/agentrig/SKILL.md)

---

## Why AgentRig?

Testing real tool-calling agents usually breaks in three places:

1. **Real side effects** — running tests hits real databases, payment APIs, or sends emails.
2. **Brittle mocks** — pure VCR fails the moment a prompt tweak slightly changes tool arguments.
3. **Silent regressions** — an agent "finishes without crashing" (`completed`), while skipping a required lookup or calling a forbidden write tool.

AgentRig intercepts tools **inside the agent framework without modifying your agent code**, enforces strict **`completed != pass`** verdicts (`0` pass, `2` regression, `3` inconclusive), and lives directly in your Git repository as plain YAML/Python files — **no database, no server, no Docker required**.

### Supported Frameworks (Zero Business Code Changes)

| Framework | Interception Point | Status |
|---|---|---|
| **LangGraph** | `ToolNode` wrapper (middleware preserved) | Tested end-to-end |
| **Agno** (`Agent` / `Team`) | `tool_hooks` + recursive team member hooks | Tested end-to-end |
| **OpenAI Agents SDK** | `FunctionTool.on_invoke_tool` | Built-in |
| **PydanticAI** | Function toolset wrappers | Built-in |
| **AgentScope 2.x** | `Toolkit` tool wrappers | Built-in |
| **Plain Python** | `@agentrig.tool` + `callable(messages)` | Tested end-to-end |

---

## Install

4 pure-Python runtime dependencies (`pydantic`, `pyyaml`, `jsonschema`, `httpx`):

```bash
pip install agentrig
# or
uv add --dev agentrig
```

---

## 30-Second Quickstart

### Option 1: One-Prompt Coding Agent Setup (Claude Code / Codex / Cursor / Antigravity)

```bash
agentrig skill install --target all
```

Then ask your Coding Agent:

> *"Set up AgentRig regression tests for `src/agent.py:app`, making sure write/destructive tools are guarded."*

The bundled `SKILL.md` guides the Coding Agent to run `agentrig inspect --json`, capture safe fixtures via `agentrig record --guard read_only`, tighten assertions, and loop on `agentrig test --format json` until green.

### Option 2: Try the Bundled Zero-API-Key Example

```bash
# 1. Inspect framework, tools, and inferred side-effect risk
agentrig inspect examples/refund_agent/agent.py:agent --json

# 2. Run baseline (v1 -> PASSED, exit code 0) and save it
agentrig test --config examples/refund_agent/agentrig.yaml --save-baseline v1 --report

# 3. Compare regressed version (v2-regressed -> REGRESSED, exit code 2) + offline HTML diff
agentrig diff --config examples/refund_agent/agentrig.yaml \
  --baseline v1 --version v2-regressed --report
```

### Option 3: Use Directly Inside `pytest`

```python
import agentrig
from my_app.agent import app

def test_refund_requires_lookup_first():
    # fallback="simulate" synthesizes schema-valid tool results if prompt edits shift arguments
    with agentrig.replay(".agentrig/fixtures/refund.yaml", target=app, fallback="simulate") as rig:
        result = app.invoke({"messages": [("user", "Please refund order ORD-10086")]})

    rig.assert_called_before("lookup_order", "create_refund")
    rig.assert_not_called("delete_order")
    assert "refund" in result["messages"][-1].content.lower()
```

---

## Core Concepts

### 3 Clear Tool Modes

| Mode | Behavior | Best For |
|---|---|---|
| `replay` *(default)* | Deterministic cassette replay (exact or subset arg matching + `ignored_paths`). | Fast, zero-side-effect CI regression gates |
| `simulate` *(or `fallback: simulate`)* | Synthesizes realistic, JSON-Schema-validated tool outputs from tool schema + prior recorded examples. | Prompt/model refactors where tool args drift slightly |
| `live` | Executes real tools permitted by `guard` (`read_only` allows reads and blocks/simulates write & destructive tools). | Safe recording via `agentrig record --guard read_only` |

### 7 CLI Commands

- `agentrig init` — scaffold `agentrig.yaml`, `.agentrig/`, optional GitHub Action (`--ci`), and skill (`--with-skill`)
- `agentrig inspect <entry> [--json]` — probe framework, tool schemas, side-effect risk, and suggested config
- `agentrig record "<prompt>" --save <slug> --guard read_only` — safely record tool fixtures and a starter case
- `agentrig test [--tag TAG] [--exclude-tag TAG] [--filter REGEX] [--rerun-failed [last|<run_id>]] [--warmup] [--retry-inconclusive N] [--repeat N] [--report]` — run suite with strict exit codes (`0` / `2` / `3`), `pass@k`/`pass^k` stability tracking, partial-cost attribution, and ATIF trajectory export
- `agentrig diff --baseline <name> [--candidate <run_id|last>] [--report]` — apples-to-apples A/B comparison across overlapping cases (tool trajectory diff, P50/P95 latency, KV cache hit rate, cost, tag matrix, and CI regression gates)
- `agentrig report <run_id|last> --out report.html` — regenerate single-file offline HTML report
- `agentrig skill install|show` — install or print the bundled Coding Agent `SKILL.md`

### Semantic Rubric Judge, Glob Pricing & CI Gates

Combine deterministic tool contracts with optional LLM-as-a-Judge rubrics and non-functional regression gates directly in `agentrig.yaml`:

```yaml
judge:
  base_url: https://api.openai.com/v1
  model: gpt-4.1-mini
  api_key_env: OPENAI_API_KEY

pricing:
  gpt-4.1-mini:
    input_per_million: 0.40
    output_per_million: 1.60
    cached_input_per_million: 0.10
  "gpt-4.1-*":            # glob fallback; unpriced sub-models are flagged without zeroing total cost
    input_per_million: 2.00
    output_per_million: 8.00

gates:                    # enforced by `agentrig diff` (exit code 2 on regression)
  max_token_increase_pct: 10
  max_cost_increase_pct: 15
  max_cost_per_case_usd: 0.05
  min_cache_hit_rate: 0.70
  max_p95_latency_increase_pct: 25
```

And declare semantic assertions in any case YAML via `expect.rubric` (single) or `expect.rubrics` (multiple):

```yaml
tags: [p0, tone]
expect:
  require_tools: [lookup_order]
  rubric: "Asks the user to confirm before issuing a refund without exposing internal system details."
```

---

## Legacy Full-Stack Platform Archive

The earlier v0.4 full-stack server/DB/React platform is preserved intact on the `archive/v0.4-platform` branch and `v0.4.0a0` tag. AgentRig v1 focuses strictly on a lean, readable, file-backed developer engine.
