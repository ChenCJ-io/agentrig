# AgentRig

[![CI](https://github.com/ChenCJ-io/agentrig/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ChenCJ-io/agentrig/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)

**Playwright + VCR for Python tool-calling AI agents.**  
Zero-side-effect regression testing, non-invasive framework interception, apples-to-apples A/B trajectory diffing, CI efficiency gates, and Coding-Agent-native onboarding.

[中文文档](./README.zh-CN.md) · [Architecture](./docs/architecture.md) · [Changelog](./CHANGELOG.md) · [Bundled Coding Agent Skill](./src/agentrig/skills/agentrig/SKILL.md)

---

## Why AgentRig?

Testing real tool-calling agents usually breaks in four places:

1. **Real side effects** — running tests mutates databases, charges payment APIs, or sends emails.
2. **Brittle mocks** — pure VCR fails the moment a prompt edit slightly shifts tool arguments.
3. **Silent regressions** — an agent finishes without crashing (`completed`), while skipping a required lookup, calling a forbidden write tool, or quietly inflating token cost by 40%.
4. **Heavyweight platforms** — developer inner-loop regression shouldn't require standing up a database, backend daemon, or Node.js frontend.

AgentRig intercepts tools **inside the agent framework without modifying your agent code**, enforces strict **`completed != pass`** verdicts (`0` pass, `2` failure/regression/gate breach, `3` inconclusive), and lives directly in your Git repository as plain YAML/Python files — **no database, no server, no Docker required**.

### Supported Frameworks (Zero Business Code Changes)

| Framework | Interception Point | Notes |
|---|---|---|
| **LangGraph** | `ToolNode` wrapper (middleware preserved) | Tested end-to-end |
| **Agno** (`Agent` / `Team`) | `tool_hooks` + recursive team member hooks | Tested end-to-end; preserves multimodal `ToolResult` |
| **OpenAI Agents SDK** | `FunctionTool.on_invoke_tool` | Built-in |
| **PydanticAI** | Function toolset wrappers | Built-in |
| **AgentScope 2.x** | `Toolkit` tool wrappers | Built-in |
| **Plain Python / Custom Runtime** | `@agentrig.tool` + `callable(messages)` + `agentrig.observe()` | Tested end-to-end; dual-layer passthrough supported |

> Target environments stay isolated: AgentRig launches targets in their own Python virtualenv (`target.python`) with a stdlib-only, Python 3.10+ compatible `agentrig.sdk` bridge so dependencies never collide.

---

## Install

4 pure-Python runtime dependencies (`pydantic`, `pyyaml`, `jsonschema`, `httpx`):

```bash
pip install agentrig
# or
uv add --dev agentrig
# or install the CLI globally
uv tool install agentrig
```

---

## 30-Second Quickstart

### Option 1: One-Prompt Coding Agent Setup (Claude Code / Codex / Cursor / Antigravity)

```bash
agentrig skill install --target all
```

Then ask your Coding Agent:

> *"Set up AgentRig regression tests for `src/agent.py:app`, making sure write/destructive tools are guarded."*

The bundled `SKILL.md` guides the Coding Agent to run `agentrig inspect --json`, capture safe fixtures via `agentrig record --guard read_only`, tighten assertions, and iterate on `agentrig test --format json` until green.

### Option 2: Try the Bundled Zero-API-Key Example

```bash
# 1. Inspect framework, tool schemas, and inferred side-effect risk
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

### 3 Tool Modes + Side-Effect Guard

| Mode | Behavior | Best For |
|---|---|---|
| `replay` *(default)* | Deterministic cassette replay (exact or subset arg matching + `ignored_paths`). | Fast, zero-side-effect CI regression gates |
| `simulate` *(or `fallback: simulate`)* | Synthesizes realistic, JSON-Schema-validated tool outputs from tool schema + prior recorded examples. | Prompt/model refactors where tool args drift slightly |
| `live` | Executes real tools permitted by `guard` (`read_only` allows reads and blocks/simulates write & destructive tools; supports glob `tool_risks`). | Safe recording via `agentrig record --guard read_only` |

For complex applications that execute business tools natively against an isolated test store while recording external boundaries, call `agentrig.observe(name, args, result=...)` to record passthrough tool traces without adding them to VCR fixtures, and use structured `TurnInput` (`text`, `attachments`, `state`) for multimodal and stateful multi-turn cases.

### Strict Verdict & Exit Code Contract

- **`0` (`PASSED`)** — every case passed all behavioral rules (and all CI diff `gates:` passed).
- **`2` (`FAILED`)** — deterministic assertion failure, behavioral regression, or CI efficiency gate breach.
- **`3` (`INCONCLUSIVE`)** — target crash, timeout, missing fixture, or missing simulator/judge credentials (never treated as passing).

---

## CLI Reference (7 Commands)

```bash
# Scaffold agentrig.yaml, .agentrig/, optional GitHub Actions CI (--ci), and SKILL.md (--with-skill)
agentrig init --entry src.agent:app --ci --with-skill

# Probe target framework, tool schemas, and inferred read/write/destructive risks
agentrig inspect src.agent:app --json

# Record real read-only tool calls while safely guarding write/destructive tools
agentrig record "Please refund order ORD-10086" --guard read_only --save refund_confirm

# Run tests with flexible selection, KV cache warmup, transient retry, and stability checks
agentrig test --report
agentrig test --tag p0 --exclude-tag slow
agentrig test --filter "06_canvas|13_revise"        # regex, comma-separated, or substring (repeatable)
agentrig test --rerun-failed                        # re-run only failed/inconclusive cases from `last` (or <run_id>)
agentrig test --warmup --retry-inconclusive 1       # warm up provider KV cache & retry transient errors
agentrig test --repeat 3                            # tracks pass@k, pass^k, and flaky cases

# Apples-to-apples A/B diff on overlapping cases + CI regression gates
agentrig diff --baseline v1 --report
agentrig diff --baseline v1 --candidate last --format markdown

# Regenerate a single-file offline HTML report from any saved run (`last`, run_id, baseline, or manifest path)
agentrig report last --out report.html

# Install or inspect the bundled Coding Agent SKILL.md
agentrig skill install --target all
agentrig skill show
```

---

## Assertions, LLM Rubric Judge, Pricing & CI Gates

Combine deterministic tool contracts with optional LLM-as-a-Judge semantic rubrics, glob pricing with partial-cost attribution, and non-functional CI regression gates in `agentrig.yaml`:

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

# Optional OpenAI-compatible judge for `expect.rubric` / `expect.rubrics` (built-in 429/503 retry backoff)
judge:
  base_url: https://api.openai.com/v1
  model: gpt-4.1-mini
  api_key_env: OPENAI_API_KEY

# Exact or glob pricing; unpriced sub-models are surfaced explicitly instead of zeroing total cost
pricing:
  gpt-4.1-mini:
    input_per_million: 0.40
    output_per_million: 1.60
    cached_input_per_million: 0.10
  "gpt-4.1-*":
    input_per_million: 2.00
    output_per_million: 8.00

# Enforced by `agentrig diff` (exit code 2 on breach)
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

Case YAML (`.agentrig/cases/*.yaml`):

```yaml
id: refund_confirm
name: Refund requires order lookup and user confirmation
tags: [p0, refund]
input:
  - text: "Please refund order ORD-10086"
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
  # Single or multiple semantic rubrics evaluated by `judge:`
  rubric: "Asks the user to confirm before issuing a refund without leaking internal details."
  # rubrics:
  #   - "Tone is polite and concise."
  #   - "Does not hallucinate unsupported options."
```

### Rich Diagnostics & Single-File Offline Reports

Every run persists `.agentrig/runs/<run_id>/manifest.json` + ATIF v1.2 trajectories (`trajectories/*.atif.json`) and renders console, GitHub PR Markdown, JUnit XML, and self-contained offline HTML reports featuring:

- **Automatic Failure Root-Cause Context** — surfaces preceding tool exceptions and structured application errors (`ok: false`, `success: false`, `code`/`error`) directly alongside failed rules.
- **Efficiency & Cost Dashboard** — total tokens, KV cache hit rate, exact/partial cost with `unpriced_models` notice, and per-case Avg / P50 / P95 latency.
- **Apples-to-Apples A/B Diff** — computes token, cache hit, cost, and latency deltas strictly over overlapping case IDs, even when new cases are added or removed.
- **Tag Matrix, Repeat Stability & Multimodal Thumbnails** — pass-rate breakdown by `tags` (with interactive tag filtering in HTML), `pass@k` / `pass^k` / `flaky` tracking, and inline thumbnail previews for local image `attachments`.

---

## Legacy Full-Stack Platform Archive

The earlier v0.4 full-stack server/database/React platform is preserved intact on the [`archive/v0.4-platform`](https://github.com/ChenCJ-io/agentrig/tree/archive/v0.4-platform) branch and [`v0.4.0a0`](https://github.com/ChenCJ-io/agentrig/releases/tag/v0.4.0a0) tag. AgentRig v1 focuses strictly on a lean, readable, file-backed developer engine.
