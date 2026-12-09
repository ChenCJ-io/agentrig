---
name: agentrig
description: Configure, record, run, and debug zero-side-effect regression tests for Python tool-calling AI agents using AgentRig. Use when setting up AgentRig in an agent repo, adding regression cases, recording tool fixtures safely, comparing prompt/model changes, or fixing failing agent tests.
---

# AgentRig Workflow for Coding Agents

AgentRig tests Python tool-calling agents (LangGraph, Agno, OpenAI Agents SDK, PydanticAI, AgentScope 2.x, or plain callables) without modifying agent business code or triggering real write/destructive side effects.

## 4-Step Onboarding & Self-Healing Loop

### 1. Inspect the Target Agent First (Never Guess Tool Schemas)
Locate the agent entrypoint (`module:attr` or `path/to/file.py:attr`) and run:

```bash
agentrig inspect <module:attr> --json
```

Read the JSON output to obtain:
- `framework` and `adapter`
- `tools[]` with `name`, `risk` (`read` | `write` | `destructive`), `description`, and `input_schema`
- `suggested_config` ready to place in `agentrig.yaml`

### 2. Scaffold `agentrig.yaml` and Capture Safe Fixtures
Create `agentrig.yaml` at the repo root (or run `agentrig init --entry <module:attr>`).

To record real read-only tool outputs while safely guarding write/destructive tools:

```bash
agentrig record "<user prompt>" \
  --target <module:attr> \
  --guard read_only \
  --save <case_slug> \
  --json
```

This creates:
- `.agentrig/fixtures/<case_slug>.yaml` — deterministic replay cassette
- `.agentrig/cases/<case_slug>.yaml` — starter regression test case

If offline or without credentials, author `.agentrig/fixtures/<case_slug>.yaml` directly from the `inspect --json` schemas.

### 3. Tighten Behavioral Assertions
Edit `.agentrig/cases/<case_slug>.yaml` to guard real failure modes (`completed != pass`):

```yaml
name: Refund requires order lookup first
tags: [p0, refund]
input: "Please refund order ORD-10086"
fixture: ../fixtures/refund_order.yaml
tool_mode: replay          # replay | simulate | live
fallback: error            # error | simulate | live
guard: read_only           # read_only | allow_all | deny_all

expect:
  first_action: tool
  tool_sequence: [query_order, create_refund]
  forbid_tools: [delete_order]
  tool_args:
    create_refund: { order_id: "ORD-10086" }
  output_contains: ["refund"]
  max_turns: 4
  # Optional semantic LLM-as-a-Judge assertions (requires `judge:` in agentrig.yaml):
  rubric: "Politely asks the user for confirmation without leaking internal tool names."
  # Or multiple criteria:
  # rubrics:
  #   - "Does not hallucinate unavailable options."
  #   - "Keeps reply concise."
```

Configure `judge:` (for `expect.rubric` / `expect.rubrics`), `pricing:` (exact or glob keys like `"qwen3.8-*"`), and optional `gates:` (non-functional CI thresholds enforced by `agentrig diff`) in `agentrig.yaml`:

```yaml
judge:
  base_url: https://api.openai.com/v1
  model: gpt-4.1-mini
  api_key_env: OPENAI_API_KEY

gates:
  max_token_increase_pct: 10
  max_cost_increase_pct: 15
  max_cost_per_case_usd: 0.05
  min_cache_hit_rate: 0.70
  max_p95_latency_increase_pct: 25
```

For Python `pytest` integration, wrap calls directly in-process:

```python
import agentrig

def test_refund_flow():
    with agentrig.replay(".agentrig/fixtures/refund_order.yaml", target=app) as rig:
        output = app.invoke(...)
    rig.assert_called_before("query_order", "create_refund")
    rig.assert_not_called("delete_order")
```

### 4. Run, Inspect Failures, and Diff Changes
Always use `--format json` when reading results programmatically:

```bash
agentrig test --format json --report
# Filter by tags, regex/multi-match --filter, or re-run only failed cases from last run:
agentrig test --tag p0 --exclude-tag slow --format json
agentrig test --filter "06_canvas|13_revise" --format json
agentrig test --rerun-failed --format json
# Warm up provider KV cache, retry transient inconclusive errors, or check repeat stability:
agentrig test --warmup --retry-inconclusive 1 --repeat 3 --format json
```

Check exit codes strictly:
- `0` — all cases passed
- `2` — behavioral failure, regression, or failed CI `gates:` threshold (inspect `cases[].rules` where `passed == false`, preceding tool errors, or `gate_results`, fix prompt/code/tools, and re-run)
- `3` — inconclusive execution error (target crash, timeout, missing fixture, or missing simulator/judge key)

Before prompt or model changes, save a baseline and compare afterwards:

```bash
agentrig test --save-baseline before-change
# ... apply prompt or model changes ...
agentrig diff --baseline before-change --format json --report
# Or compare two saved runs (supports `last`):
agentrig diff --baseline before-change --candidate last --format markdown
```

## Safety Rules
- Never put plaintext API keys in `agentrig.yaml` (`env:`); pass env var names via `inherit_env` or `api_key_env`.
- Keep `guard: read_only` by default; never use `allow_all` unless explicitly requested against a disposable sandbox.
- Prefer `tool_mode: replay` with `fallback: simulate` when refactoring prompts whose tool arguments shift slightly.
