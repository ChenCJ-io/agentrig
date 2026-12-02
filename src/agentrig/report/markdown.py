"""GitHub PR Markdown and JUnit XML formatters."""

from __future__ import annotations

import xml.etree.ElementTree as ElementTree

from ..schema import DiffReport, RunReport

_ICONS = {"passed": "✅", "failed": "❌", "inconclusive": "⚠️"}


def render_run_markdown(report: RunReport) -> str:
    lines = [
        "## AgentRig Regression Report",
        "",
        (
            f"**Verdict:** {_ICONS[report.verdict]} **{report.verdict.upper()}** "
            f"(exit code `{report.exit_code}`) · "
            f"`{report.target}@{report.version}` · mode `{report.tool_mode}`"
        ),
        "",
        "| Status | Case | Tools | Tokens | Duration |",
        "|---|---|---|---|---|",
    ]
    for case in report.cases:
        tokens = case.input_tokens + case.output_tokens
        src = ", ".join(f"{n} {k}" for k, n in sorted(case.sources_summary.items())) or "0"
        lines.append(
            f"| {_ICONS[case.verdict]} {case.verdict} | `{case.case_id}` — {_cell(case.name)} "
            f"| {src} | {tokens:,} | {case.duration_seconds:.2f}s |"
        )
    problems = [c for c in report.cases if c.verdict != "passed"]
    if problems:
        lines.extend(["", "### Failures & Inconclusive Cases", ""])
        for case in problems:
            lines.append(f"- **`{case.case_id}`** ({case.verdict})")
            if case.error:
                lines.append(f"  - Error: `{case.error}`")
            for rule in case.failed_rules:
                lines.append(f"  - `{rule.rule}`: {rule.detail}")
    lines.extend(
        [
            "",
            (
                f"Run `{report.run_id}` · "
                f"{report.total_input_tokens:,} in / {report.total_output_tokens:,} out tokens · "
                f"{report.elapsed_seconds:.2f}s"
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def render_diff_markdown(diff: DiffReport) -> str:
    lines = [
        "## AgentRig A/B Diff Report",
        "",
        (
            f"**Verdict:** {_ICONS[diff.verdict]} **{diff.verdict.upper()}** "
            f"(exit code `{diff.exit_code}`) · "
            f"`{diff.baseline_id}` → `{diff.candidate_id}`"
        ),
        "",
        (
            f"- Regressed: **{diff.count('regressed')}** · "
            f"Fixed: **{diff.count('fixed')}** · "
            f"Still failing: **{diff.count('still_failing')}** · "
            f"Unchanged passed: **{diff.count('unchanged_passed')}**"
        ),
        "",
        "| Change | Case | Baseline → Candidate | Tool Diffs |",
        "|---|---|---|---|",
    ]
    for item in diff.cases:
        changed = sum(1 for step in item.tool_diffs if step.status != "same")
        lines.append(
            f"| `{item.status}` | `{item.case_id}` | "
            f"{item.baseline_verdict or '-'} → {item.candidate_verdict or '-'} | "
            f"{changed} changed step(s) |"
        )
    return "\n".join(lines) + "\n"


def render_junit_xml(report: RunReport) -> str:
    suite_attrs = {
        "name": f"{report.target}@{report.version}",
        "tests": str(len(report.cases)),
        "failures": str(report.count("failed")),
        "errors": str(report.count("inconclusive")),
        "time": f"{report.elapsed_seconds:.3f}",
    }
    root = ElementTree.Element("testsuites", {**suite_attrs, "name": "agentrig"})
    suite = ElementTree.SubElement(root, "testsuite", suite_attrs)
    for case in report.cases:
        node = ElementTree.SubElement(
            suite,
            "testcase",
            {
                "classname": report.target,
                "name": case.case_id,
                "time": f"{case.duration_seconds:.3f}",
            },
        )
        if case.verdict == "passed":
            continue
        details = [f"{r.rule}: {r.detail}" for r in case.failed_rules]
        if case.error:
            details.insert(0, case.error)
        child = ElementTree.SubElement(
            node,
            "failure" if case.verdict == "failed" else "error",
            {"message": details[0] if details else case.verdict},
        )
        child.text = "\n".join(details)
    ElementTree.indent(root)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        + ElementTree.tostring(root, encoding="unicode")
        + "\n"
    )


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")
