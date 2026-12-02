# AgentRig v1 Architecture

AgentRig v1 is a lean, file-backed regression testing engine (~6.8k lines across small, single-responsibility strict-typed Python modules) with **zero database, zero server daemon, and zero Node.js build chain**.

## Module Map

```text
src/agentrig/
├── __init__.py        # Public Python/pytest API: replay(), record(), tool(), current()
├── schema.py          # Strict Pydantic v2 contracts (Config, Case, Fixture, RunReport, DiffReport)
├── config.py          # YAML discovery, loading, and saving
├── pricing.py         # Strict token & USD cost attribution (missing tokens never silently become 0)
├── canonical.py       # Stable canonical JSON & SHA-256 manifest hashing
├── sdk/               # Stdlib-only, Python 3.10+ compatible target-side runtime & framework adapters
│   ├── _runtime.py    # ToolRuntime protocol + subprocess HarnessRuntime (per-call execute/return/error)
│   ├── _tools.py      # @tool decorator, ToolSpec, argument binding, return-type restoration
│   ├── harness.py     # Cross-venv subprocess entry (`python -m agentrig.sdk.harness`)
│   └── adapters/      # langgraph, agno, openai_agents, pydantic_ai, agentscope, callable (all reversible)
├── tools/             # Controlled 3-mode tool execution engine
│   ├── matcher.py     # Exact & subset argument matching with ignored_paths
│   ├── validator.py   # JSON Schema + payload size + sensitive-key checks
│   ├── guard.py       # Tool risk inference (read/write/destructive) & read_only/allow_all/deny_all guard
│   ├── simulator.py   # OpenAI-compatible Tool Simulator + deterministic guarded stub
│   └── controller.py  # Thread-safe ToolController (replay -> simulate -> guarded live + recording)
├── session.py         # In-process LocalRuntime + RigSession context manager & assertions
├── runner.py          # Isolated subprocess runner, concurrent suite execution, ATIF v1.2 export
├── inspect_target.py  # `agentrig inspect --json` probe for Coding Agents
├── evaluate/          # Rule evaluator, optional LLM rubric judge, A/B step-aligned trajectory diff
├── report/            # Terminal, GitHub Markdown, JUnit XML, and self-contained offline HTML reports
├── cli.py             # 7 commands: init, inspect, record, test, diff, report, skill
└── skills/agentrig/   # Bundled Coding Agent SKILL.md (`agentrig skill install`)
```

## Key Invariants

1. **`completed != pass`**: Every verdict strictly separates execution completion from behavioral pass (`exit 0`), regression/rule failure (`exit 2`), and inconclusive execution errors (`exit 3`).
2. **Stdlib-only SDK boundary**: `src/agentrig/sdk/` never imports third-party packages at module level and parses cleanly as Python 3.10 (enforced by AST tests in `tests/sdk/test_sdk_boundary.py`). When running a target in another virtualenv, `runner.py` bundles `agentrig.sdk` into an isolated temporary `PYTHONPATH` so AgentRig's dependencies never collide with the target agent's dependencies.
3. **Reversible framework hooks**: Every framework adapter implements `close()` to restore original hooks/wrappers, allowing repeated in-process `with agentrig.replay(..., target=app):` tests in `pytest` without wrapper stacking.
4. **File-backed evidence & ATIF compatibility**: Every `agentrig test` run writes `.agentrig/runs/<run_id>/manifest.json` and ATIF v1.2 trajectory files under `trajectories/*.atif.json`.
