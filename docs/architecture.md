# AgentRig v1 Architecture

AgentRig v1 is a lean, file-backed regression testing engine (~8.6k lines across small, single-responsibility strict-typed Python modules) with **zero database, zero server daemon, and zero Node.js build chain**.

## Module Map

```text
src/agentrig/
├── __init__.py        # Public Python/pytest API: replay(), record(), tool(), observe(), current()
├── schema.py          # Strict Pydantic v2 contracts (Config, Case, Fixture, RunReport, DiffReport, DiffGates)
├── config.py          # YAML discovery, tag/regex/multi-filter case loading, `--rerun-failed`, `last` run lookup
├── pricing.py         # Strict & partial multi-model USD cost attribution with glob rate fallback
├── canonical.py       # Stable canonical JSON & SHA-256 manifest hashing
├── sdk/               # Stdlib-only, Python 3.10+ compatible target-side runtime & framework adapters
│   ├── _runtime.py    # ToolRuntime protocol + subprocess HarnessRuntime (intercept + observe passthrough)
│   ├── _tools.py      # @tool decorator, ToolSpec, argument binding, return-type restoration
│   ├── harness.py     # Cross-venv subprocess entry (`python -m agentrig.sdk.harness`)
│   └── adapters/      # langgraph, agno (ToolResult-safe), openai_agents, pydantic_ai, agentscope, callable
├── tools/             # Controlled 3-mode tool execution engine
│   ├── matcher.py     # Exact & subset argument matching with ignored_paths
│   ├── validator.py   # JSON Schema + payload size + sensitive-key checks
│   ├── guard.py       # Tool risk inference (read/write/destructive), glob tool_risks, live guard policies
│   ├── simulator.py   # OpenAI-compatible Tool Simulator/Judge client (429/503 retry backoff) + guarded stub
│   └── controller.py  # Thread-safe ToolController (replay -> simulate -> guarded live + recording + observe)
├── session.py         # In-process LocalRuntime + RigSession context manager & assertions
├── runner.py          # Isolated subprocess runner, warmup, retry_inconclusive, repeat stability, ATIF v1.2 export
├── inspect_target.py  # `agentrig inspect --json` probe for Coding Agents
├── evaluate/          # Deterministic rules, LLM rubric judge (`expect.rubric`/`rubrics`), apples-to-apples diff & CI gates
├── report/            # Diagnostics helper + Terminal, GitHub PR Markdown, JUnit XML, and offline HTML reports
├── cli.py             # 7 commands: init, inspect, record, test, diff, report, skill
└── skills/agentrig/   # Bundled Coding Agent SKILL.md (`agentrig skill install`)
```

## Key Invariants

1. **`completed != pass`**: Every verdict strictly separates execution completion from behavioral pass (`exit 0`), behavioral failure / regression / CI gate breach (`exit 2`), and inconclusive execution errors (`exit 3`).
2. **Stdlib-only SDK boundary**: `src/agentrig/sdk/` never imports third-party packages at module level and parses cleanly as Python 3.10 (enforced by AST tests in `tests/sdk/test_sdk_boundary.py`). When running a target in another virtualenv, `runner.py` bundles `agentrig.sdk` into an isolated temporary `PYTHONPATH` so AgentRig's dependencies never collide with the target agent's dependencies.
3. **Reversible framework hooks**: Every framework adapter implements `close()` to restore original hooks/wrappers, allowing repeated in-process `with agentrig.replay(..., target=app):` tests in `pytest` without wrapper stacking.
4. **Honest attribution & apples-to-apples diffs**: Missing token fields are never silently treated as zero; unpriced sub-models are surfaced via `unpriced_models` and `cost_complete: false` instead of erasing priced model totals; A/B diff efficiency metrics are always computed over overlapping case IDs.
5. **File-backed evidence & ATIF compatibility**: Every `agentrig test` run writes `.agentrig/runs/<run_id>/manifest.json` and ATIF v1.2 trajectory files under `trajectories/*.atif.json`.
