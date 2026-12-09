"""AgentRig v1 CLI: init, inspect, record, test, diff, report, skill."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, cast

import yaml

from . import __version__
from .config import (
    DEFAULT_CONFIG_NAME,
    find_project_config,
    load_cases,
    load_project_config,
    load_run_report,
    resolve_failed_case_ids,
    save_case_file,
    save_fixture_file,
)
from .evaluate import compare_runs
from .inspect_target import build_inspection_report, render_inspection_console
from .report import (
    render_diff_console,
    render_diff_html,
    render_diff_markdown,
    render_junit_xml,
    render_run_console,
    render_run_html,
    render_run_markdown,
)
from .runner import record_interaction, run_suite, suggest_case_from_recording
from .schema import AdapterName, GuardPolicy, ProjectConfig, TargetConfig, ToolMode
from .sdk.adapters import ADAPTER_NAMES
from .skills import install_skill, read_skill_markdown
from .tools.simulator import ToolSimulator

_GITHUB_WORKFLOW_TEMPLATE = """name: AgentRig Regression Gate

on:
  pull_request:

jobs:
  agentrig:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
      - run: uv pip install --system agentrig
      - name: Run AgentRig regression tests
        env:
          OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
        run: agentrig test --format markdown --report agentrig-report.html > pr-summary.md
      - name: Upload offline HTML report
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: agentrig-report
          path: agentrig-report.html
"""


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return int(args.handler(args))
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3


def _cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.dir).resolve()
    config_path = root / DEFAULT_CONFIG_NAME
    if config_path.exists() and not args.force:
        raise ValueError(f"{config_path} already exists (pass --force to overwrite)")

    entry = args.entry or "src.agent:app"
    starter: dict[str, Any] = {
        "version": 1,
        "target": {
            "name": args.name or root.name or "agent",
            "entry": entry,
            "adapter": args.adapter,
            "factory": bool(args.factory),
        },
        "cases_dir": ".agentrig/cases",
        "fixtures_dir": ".agentrig/fixtures",
        "runs_dir": ".agentrig/runs",
        "tool_mode": "replay",
        "fallback": "error",
        "guard": "read_only",
    }
    root.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        yaml.safe_dump(starter, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    (root / ".agentrig" / "cases").mkdir(parents=True, exist_ok=True)
    (root / ".agentrig" / "fixtures").mkdir(parents=True, exist_ok=True)

    created = [str(config_path)]
    if args.ci:
        wf = root / ".github" / "workflows" / "agentrig.yml"
        wf.parent.mkdir(parents=True, exist_ok=True)
        wf.write_text(_GITHUB_WORKFLOW_TEMPLATE, encoding="utf-8")
        created.append(str(wf))
    if args.with_skill:
        paths = install_skill(root, target="agents")
        created.extend(str(p) for p in paths)

    if args.json:
        print(json.dumps({"initialized": created}, ensure_ascii=False, indent=2))
    else:
        print(f"Initialized AgentRig in {root}:")
        for item in created:
            print(f"  + {item}")
        print("\nNext steps:")
        print(f"  1. agentrig inspect {entry} --json")
        print(f'  2. agentrig record "your test prompt" --target {entry} --save smoke')
        print("  3. agentrig test --report")
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    cwd = Path(args.cwd).resolve()
    target = TargetConfig(
        name=args.name or "agent",
        entry=args.entry,
        adapter=cast(AdapterName, args.adapter),
        factory=bool(args.factory),
        python=args.python,
        cwd=".",
    )
    report = asyncio.run(build_inspection_report(target, project_root=cwd))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_inspection_console(report))
    return 0


def _cmd_record(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve() if args.config else find_project_config()
    project_root = config_path.parent if config_path is not None else Path.cwd().resolve()
    config: ProjectConfig | None = (
        load_project_config(config_path) if config_path is not None else None
    )

    if args.target:
        target = TargetConfig(
            name=args.name or (config.target.name if config else "agent"),
            entry=args.target,
            adapter=cast(
                AdapterName, args.adapter or (config.target.adapter if config else "auto")
            ),
            factory=bool(args.factory or (config.target.factory if config else False)),
            python=args.python or (config.target.python if config else None),
            cwd=args.cwd or (config.target.cwd if config else "."),
            env=dict(config.target.env) if config else {},
            inherit_env=list(config.target.inherit_env) if config else [],
            version=args.version or (config.target.version if config else "local"),
        )
    elif config is not None:
        target = config.target
    else:
        raise ValueError("specify --target module:attr or create agentrig.yaml first")

    guard = cast(GuardPolicy, args.guard or (config.guard if config else "read_only"))
    simulator = ToolSimulator(config.simulator) if (config and config.simulator) else None
    messages = list(args.prompt)
    described, turns, fixture = asyncio.run(
        record_interaction(
            target=target,
            project_root=project_root,
            messages=messages,
            guard=guard,
            allow_tools=config.allow_tools if config else None,
            deny_tools=config.deny_tools if config else None,
            tool_risks=config.tool_risks if config else None,
            simulator=simulator,
            initial_state=config.initial_state if config else None,
            timeout=args.timeout,
        )
    )

    slug = args.save
    fixtures_dir = project_root / (config.fixtures_dir if config else ".agentrig/fixtures")
    cases_dir = project_root / (config.cases_dir if config else ".agentrig/cases")
    fixture_path = fixtures_dir / f"{slug}.yaml"
    case_path = cases_dir / f"{slug}.yaml"

    save_fixture_file(fixture_path, fixture)
    rel_fixture = _relpath(case_path.parent, fixture_path)
    case_spec = suggest_case_from_recording(
        case_id=slug,
        name=args.case_name or slug.replace("_", " ").replace("-", " ").title(),
        messages=messages,
        fixture_ref=rel_fixture,
        turns=turns,
        guard=guard,
    )
    if not args.fixture_only:
        save_case_file(case_path, case_spec)

    has_error = any(turn.error for turn in turns)
    summary = {
        "target": target.entry,
        "framework": (described.get("runtime") or {}).get("framework"),
        "guard": guard,
        "recorded_calls": len(fixture.calls),
        "fixture_path": str(fixture_path),
        "case_path": None if args.fixture_only else str(case_path),
        "turns": [turn.model_dump(mode="json") for turn in turns],
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(
            f"Recorded {len(fixture.calls)} tool call(s) under guard={guard}:\n"
            f"  fixture: {fixture_path}"
        )
        if not args.fixture_only:
            print(f"  case:    {case_path}")
        if has_error:
            for turn in turns:
                if turn.error:
                    print(f"  warning (turn {turn.turn}): {turn.error}", file=sys.stderr)
    return 3 if has_error else 0


def _cmd_test(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve() if args.config else find_project_config()
    if config_path is None:
        raise FileNotFoundError(
            f"could not find {DEFAULT_CONFIG_NAME}; run `agentrig init` or pass --config"
        )
    project_root = config_path.parent
    config = load_project_config(config_path)
    if args.concurrency is not None:
        config = config.model_copy(update={"concurrency": args.concurrency})
    if args.repeat is not None:
        config = config.model_copy(update={"repeat": args.repeat})
    if args.max_cost is not None:
        config = config.model_copy(update={"max_cost_usd": args.max_cost})
    if args.warmup:
        config = config.model_copy(update={"warmup": True})
    if args.retry_inconclusive is not None:
        config = config.model_copy(update={"retry_inconclusive": args.retry_inconclusive})

    rerun_case_ids: set[str] | None = None
    if args.rerun_failed is not None:
        runs_dir = (project_root / config.runs_dir).resolve()
        source_run_id, failed_ids = resolve_failed_case_ids(args.rerun_failed, runs_dir=runs_dir)
        if not failed_ids:
            if args.format == "json":
                print(
                    json.dumps(
                        {
                            "verdict": "passed",
                            "exit_code": 0,
                            "rerun_source_run_id": source_run_id,
                            "cases": [],
                            "message": "no failed or inconclusive cases to re-run",
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print(f"No failed or inconclusive cases in run {source_run_id}; nothing to re-run.")
            return 0
        rerun_case_ids = set(failed_ids)

    explicit = [Path(p) for p in args.cases] if args.cases else None
    cases = load_cases(
        project_root,
        config,
        case_filter=args.filter,
        tags=args.tag,
        exclude_tags=args.exclude_tag,
        case_ids=rerun_case_ids,
        explicit_paths=explicit,
    )
    if not cases:
        raise FileNotFoundError(
            f"no test cases found under {(project_root / config.cases_dir).resolve()}"
        )

    report, run_dir = asyncio.run(
        run_suite(
            config,
            cases,
            project_root=project_root,
            tool_mode_override=cast(ToolMode | None, args.mode),
            version_override=args.version,
            save_baseline=args.save_baseline,
            persist_run=not args.no_save,
        )
    )

    html_path: Path | None = None
    if args.report is not None:
        html_path = (
            Path(args.report).resolve()
            if args.report != "__default__"
            else (
                (run_dir / "report.html")
                if run_dir is not None
                else (project_root / "agentrig-report.html")
            )
        )
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(render_run_html(report), encoding="utf-8")

    if args.junit:
        junit_path = Path(args.junit).resolve()
        junit_path.parent.mkdir(parents=True, exist_ok=True)
        junit_path.write_text(render_junit_xml(report), encoding="utf-8")

    if args.format == "json":
        payload = report.model_dump(mode="json")
        if html_path is not None:
            payload["html_report"] = str(html_path)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif args.format == "markdown":
        print(render_run_markdown(report), end="")
    elif args.format == "junit":
        print(render_junit_xml(report), end="")
    else:
        print(render_run_console(report, html_report=html_path))

    return report.exit_code


def _cmd_diff(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve() if args.config else find_project_config()
    project_root = config_path.parent if config_path is not None else Path.cwd().resolve()
    config = load_project_config(config_path) if config_path is not None else None
    runs_dir = (project_root / (config.runs_dir if config else ".agentrig/runs")).resolve()

    baseline = load_run_report(args.baseline, runs_dir=runs_dir)
    if args.candidate:
        candidate = load_run_report(args.candidate, runs_dir=runs_dir)
        run_dir: Path | None = None
    else:
        if config is None:
            raise FileNotFoundError(
                f"could not find {DEFAULT_CONFIG_NAME}; pass --candidate or run inside a project"
            )
        if args.warmup:
            config = config.model_copy(update={"warmup": True})
        if args.retry_inconclusive is not None:
            config = config.model_copy(update={"retry_inconclusive": args.retry_inconclusive})
        cases = load_cases(
            project_root,
            config,
            case_filter=args.filter,
            tags=args.tag,
            exclude_tags=args.exclude_tag,
        )
        if not cases:
            raise FileNotFoundError("no test cases found to run candidate comparison")
        candidate, run_dir = asyncio.run(
            run_suite(
                config,
                cases,
                project_root=project_root,
                tool_mode_override=cast(ToolMode | None, args.mode),
                version_override=args.version,
                persist_run=True,
            )
        )

    diff = compare_runs(baseline, candidate, gates=config.gates if config else None)

    html_path: Path | None = None
    if args.report is not None:
        html_path = (
            Path(args.report).resolve()
            if args.report != "__default__"
            else (
                (run_dir / "diff-report.html")
                if run_dir is not None
                else (runs_dir / f"diff_{baseline.run_id}_{candidate.run_id}.html")
            )
        )
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(render_diff_html(diff), encoding="utf-8")

    if args.format == "json":
        payload = diff.model_dump(mode="json")
        if html_path is not None:
            payload["html_report"] = str(html_path)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif args.format == "markdown":
        print(render_diff_markdown(diff), end="")
    else:
        print(render_diff_console(diff, html_report=html_path))
    return diff.exit_code


def _cmd_report(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve() if args.config else find_project_config()
    project_root = config_path.parent if config_path is not None else Path.cwd().resolve()
    config = load_project_config(config_path) if config_path is not None else None
    runs_dir = (project_root / (config.runs_dir if config else ".agentrig/runs")).resolve()

    run = load_run_report(args.run, runs_dir=runs_dir)
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_run_html(run), encoding="utf-8")
    print(f"Wrote offline HTML report: {out_path}")
    return 0


def _cmd_skill(args: argparse.Namespace) -> int:
    if args.skill_action == "show":
        print(read_skill_markdown(), end="")
        return 0
    root = Path(args.dir).resolve()
    custom = Path(args.out).resolve() if args.out else None
    paths = install_skill(root, target=args.target, custom_dir=custom)
    if args.json:
        print(json.dumps({"installed": [str(p) for p in paths]}, ensure_ascii=False, indent=2))
    else:
        print("Installed AgentRig Coding Agent skill:")
        for path in paths:
            print(f"  + {path}")
    return 0


def _relpath(start: Path, target: Path) -> str:
    try:
        return str(target.relative_to(start))
    except ValueError:
        import os

        return os.path.relpath(target, start)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentrig",
        description="Zero-side-effect regression testing and VCR replay for Python AI agents.",
    )
    parser.add_argument("--version", action="version", version=f"agentrig {__version__}")
    sub = parser.add_subparsers(dest="command")

    # init
    p_init = sub.add_parser("init", help="Initialize agentrig.yaml and starter directories.")
    p_init.add_argument("--dir", default=".", help="Project root directory (default: .)")
    p_init.add_argument("--entry", help="Target entry module:attr or file.py:attr")
    p_init.add_argument("--name", help="Target name")
    p_init.add_argument("--adapter", choices=ADAPTER_NAMES, default="auto")
    p_init.add_argument("--factory", action="store_true")
    p_init.add_argument(
        "--ci", action="store_true", help="Also write .github/workflows/agentrig.yml"
    )
    p_init.add_argument(
        "--with-skill", action="store_true", help="Also install Coding Agent SKILL.md"
    )
    p_init.add_argument("--force", action="store_true", help="Overwrite existing agentrig.yaml")
    p_init.add_argument("--json", action="store_true", help="Emit JSON output")
    p_init.set_defaults(handler=_cmd_init)

    # inspect
    p_inspect = sub.add_parser(
        "inspect", help="Probe target agent framework, tool schemas, and side-effect risk."
    )
    p_inspect.add_argument("entry", help="module:attribute or path/to/file.py:attribute")
    p_inspect.add_argument("--name", help="Target name for suggested config")
    p_inspect.add_argument("--adapter", choices=ADAPTER_NAMES, default="auto")
    p_inspect.add_argument("--factory", action="store_true")
    p_inspect.add_argument("--python", help="Target Python interpreter path")
    p_inspect.add_argument("--cwd", default=".", help="Working directory for target import")
    p_inspect.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_inspect.set_defaults(handler=_cmd_inspect)

    # record
    p_rec = sub.add_parser(
        "record", help="Record tool calls under side-effect guard into a replay fixture + case."
    )
    p_rec.add_argument("prompt", nargs="+", help="One or more user turn messages")
    p_rec.add_argument("--config", help="Path to agentrig.yaml")
    p_rec.add_argument("--target", help="Target entry module:attr or file.py:attr")
    p_rec.add_argument("--name", help="Target name")
    p_rec.add_argument("--adapter", choices=ADAPTER_NAMES)
    p_rec.add_argument("--factory", action="store_true")
    p_rec.add_argument("--python", help="Target Python interpreter path")
    p_rec.add_argument("--cwd", help="Working directory for target import")
    p_rec.add_argument("--version", help="Target version label")
    p_rec.add_argument("--guard", choices=("read_only", "allow_all", "deny_all"))
    p_rec.add_argument("--save", required=True, help="Slug name for fixture and case YAML files")
    p_rec.add_argument("--case-name", help="Human-readable case title")
    p_rec.add_argument("--fixture-only", action="store_true", help="Only write fixture YAML")
    p_rec.add_argument("--timeout", type=float, default=120.0)
    p_rec.add_argument("--json", action="store_true")
    p_rec.set_defaults(handler=_cmd_record)

    # test
    p_test = sub.add_parser("test", help="Run regression test cases.")
    p_test.add_argument("cases", nargs="*", help="Optional explicit case YAML files")
    p_test.add_argument("--config", help="Path to agentrig.yaml")
    p_test.add_argument("--mode", choices=("replay", "simulate", "live"))
    p_test.add_argument("--version", help="Override target version label")
    p_test.add_argument(
        "--filter",
        action="append",
        help="Regex, comma-separated, or substring filter on case id or name (repeatable)",
    )
    p_test.add_argument(
        "--tag",
        action="append",
        help="Only run cases matching any tag (repeatable or comma-separated)",
    )
    p_test.add_argument(
        "--exclude-tag",
        action="append",
        help="Skip cases matching any tag (repeatable or comma-separated)",
    )
    p_test.add_argument(
        "--rerun-failed",
        nargs="?",
        const="last",
        default=None,
        metavar="RUN",
        help="Re-run only failed/inconclusive cases from the last (or specified) run",
    )
    p_test.add_argument("--concurrency", type=int)
    p_test.add_argument("--repeat", type=int)
    p_test.add_argument(
        "--warmup",
        action="store_true",
        help="Run the first case serially to warm up provider prompt/KV cache before concurrency",
    )
    p_test.add_argument(
        "--retry-inconclusive",
        type=int,
        help="Retry inconclusive cases up to N times on transient errors/timeouts",
    )
    p_test.add_argument(
        "--max-cost", type=float, help="Stop running remaining cases above USD budget"
    )
    p_test.add_argument(
        "--format",
        choices=("console", "json", "markdown", "junit"),
        default="console",
    )
    p_test.add_argument(
        "--report",
        nargs="?",
        const="__default__",
        default=None,
        help="Write single-file offline HTML report (optional custom path)",
    )
    p_test.add_argument("--junit", help="Also write JUnit XML to this path")
    p_test.add_argument(
        "--save-baseline", help="Save this run as a named baseline for `agentrig diff`"
    )
    p_test.add_argument(
        "--no-save", action="store_true", help="Do not write .agentrig/runs/ artifacts"
    )
    p_test.set_defaults(handler=_cmd_test)

    # diff
    p_diff = sub.add_parser(
        "diff", help="Compare current run (or saved candidate) against a baseline."
    )
    p_diff.add_argument(
        "--baseline", required=True, help="Baseline name, run_id, last, or manifest.json path"
    )
    p_diff.add_argument(
        "--candidate", help="Optional saved candidate run_id, last, or manifest.json path"
    )
    p_diff.add_argument("--config", help="Path to agentrig.yaml")
    p_diff.add_argument("--mode", choices=("replay", "simulate", "live"))
    p_diff.add_argument("--version", help="Override candidate target version label")
    p_diff.add_argument(
        "--filter",
        action="append",
        help="Regex, comma-separated, or substring filter on case id or name (repeatable)",
    )
    p_diff.add_argument(
        "--tag",
        action="append",
        help="Only run cases matching any tag (repeatable or comma-separated)",
    )
    p_diff.add_argument(
        "--exclude-tag",
        action="append",
        help="Skip cases matching any tag (repeatable or comma-separated)",
    )
    p_diff.add_argument(
        "--warmup",
        action="store_true",
        help="Run the first case serially to warm up provider prompt/KV cache before concurrency",
    )
    p_diff.add_argument(
        "--retry-inconclusive",
        type=int,
        help="Retry inconclusive cases up to N times on transient errors/timeouts",
    )
    p_diff.add_argument("--format", choices=("console", "json", "markdown"), default="console")
    p_diff.add_argument(
        "--report",
        nargs="?",
        const="__default__",
        default=None,
        help="Write single-file offline HTML diff report",
    )
    p_diff.set_defaults(handler=_cmd_diff)

    # report
    p_rep = sub.add_parser("report", help="Render an offline HTML report from a saved run.")
    p_rep.add_argument("run", help="Run ID, baseline name, or manifest.json path")
    p_rep.add_argument("--config", help="Path to agentrig.yaml")
    p_rep.add_argument("--out", default="agentrig-report.html", help="Output HTML path")
    p_rep.set_defaults(handler=_cmd_report)

    # skill
    p_skill = sub.add_parser("skill", help="Install or inspect the bundled Coding Agent SKILL.md.")
    skill_sub = p_skill.add_subparsers(dest="skill_action", required=True)
    p_si = skill_sub.add_parser("install", help="Install SKILL.md into the repository.")
    p_si.add_argument(
        "--target",
        choices=("agents", "claude", "codex", "all"),
        default="agents",
        help="Skill directory convention (default: agents -> .agents/skills/agentrig)",
    )
    p_si.add_argument("--dir", default=".", help="Repository root directory")
    p_si.add_argument("--out", help="Custom output directory for SKILL.md")
    p_si.add_argument("--json", action="store_true")
    p_si.set_defaults(handler=_cmd_skill)

    p_ss = skill_sub.add_parser("show", help="Print the bundled SKILL.md.")
    p_ss.set_defaults(handler=_cmd_skill)

    return parser
