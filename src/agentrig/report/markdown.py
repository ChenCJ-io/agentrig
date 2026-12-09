"""GitHub PR Markdown and JUnit XML formatters."""

from __future__ import annotations

import xml.etree.ElementTree as ElementTree

from ..schema import DiffReport, RunReport
from .diagnostics import extract_error_tool_contexts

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
        status_cell = f"{_ICONS[case.verdict]} {case.verdict}"
        if case.flaky and case.passed_attempts is not None:
            status_cell += f" (flaky {case.passed_attempts}/{case.attempts})"
        elif case.retried:
            status_cell += f" (retried x{case.retry_count})"
        lines.append(
            f"| {status_cell} | `{case.case_id}` — {_cell(case.name)} "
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
            for ctx in extract_error_tool_contexts(case):
                lines.append(
                    f"  - Tool error context (Turn {ctx.turn}, `{ctx.tool}`): `{ctx.summary}`"
                )

    tag_stats = report.tag_summary()
    if tag_stats:
        lines.extend(
            [
                "",
                "### Pass Rate by Tag",
                "",
                "| Tag | Passed | Failed | Inconclusive | Pass Rate |",
                "|---|---|---|---|---|",
            ]
        )
        for tag, counts in tag_stats.items():
            rate = (counts["passed"] / counts["total"] * 100.0) if counts["total"] else 0.0
            lines.append(
                f"| `{tag}` | {counts['passed']} | {counts['failed']} "
                f"| {counts['inconclusive']} | {rate:.0f}% ({counts['passed']}/{counts['total']}) |"
            )

    summary_parts = [
        f"Run `{report.run_id}`",
        (
            f"{report.total_input_tokens:,} in "
            f"({report.total_cached_input_tokens:,} cached"
            + (
                f", {report.cache_hit_rate * 100:.1f}% hit"
                if report.cache_hit_rate is not None and report.total_cached_input_tokens > 0
                else ""
            )
            + f") / {report.total_output_tokens:,} out tokens"
        ),
    ]
    if report.total_cost_usd is not None:
        star = "*" if (not report.cost_complete or report.unpriced_models) else ""
        summary_parts.append(f"Cost `${report.total_cost_usd:.4f}{star}`")
    summary_parts.append(f"Wall `{report.elapsed_seconds:.2f}s`")
    avg_s, p50_s, p95_s = report.latency_stats()
    if avg_s is not None and p50_s is not None and p95_s is not None:
        summary_parts.append(f"Avg/P50/P95 `{avg_s:.2f}s / {p50_s:.2f}s / {p95_s:.2f}s`")

    lines.extend(["", " · ".join(summary_parts)])
    if report.unpriced_models:
        lines.append(
            f"> ⚠️ Partial cost: unpriced models `{', '.join(report.unpriced_models)}`"
        )
    repeat_stats = report.repeat_summary()
    if repeat_stats is not None:
        k = repeat_stats["attempts"]
        total = repeat_stats["total"]
        lines.append(
            f"> Repeat (`k={k}`): `pass@{k}={repeat_stats['pass_at_k']}/{total}` · "
            f"`pass^{k}={repeat_stats['pass_all_k']}/{total}` · "
            f"flaky `{repeat_stats['flaky']}`"
        )
    return "\n".join(lines) + "\n"


def render_diff_markdown(diff: DiffReport) -> str:
    compared_note = (
        f" · compared **{diff.compared_cases}** common case(s)"
        if diff.compared_cases
        else ""
    )
    lines = [
        "## AgentRig A/B Diff Report",
        "",
        (
            f"**Verdict:** {_ICONS[diff.verdict]} **{diff.verdict.upper()}** "
            f"(exit code `{diff.exit_code}`) · "
            f"`{diff.baseline_id}` → `{diff.candidate_id}`{compared_note}"
        ),
        "",
        (
            f"- Regressed: **{diff.count('regressed')}** · "
            f"Fixed: **{diff.count('fixed')}** · "
            f"Still failing: **{diff.count('still_failing')}** · "
            f"Unchanged passed: **{diff.count('unchanged_passed')}**"
        ),
    ]

    metric_rows: list[str] = []
    base_tok = diff.baseline_input_tokens + diff.baseline_output_tokens
    cand_tok = diff.candidate_input_tokens + diff.candidate_output_tokens
    if base_tok > 0 or cand_tok > 0 or diff.token_delta_pct is not None:
        delta_s = f"{diff.token_delta_pct:+.1f}%" if diff.token_delta_pct is not None else "n/a"
        metric_rows.append(
            f"| Total Tokens | {base_tok:,} ({diff.baseline_input_tokens:,} in / "
            f"{diff.baseline_output_tokens:,} out) | {cand_tok:,} "
            f"({diff.candidate_input_tokens:,} in / {diff.candidate_output_tokens:,} out) "
            f"| {delta_s} |"
        )
    if (
        diff.baseline_cache_hit_rate is not None
        and diff.candidate_cache_hit_rate is not None
        and (diff.baseline_cached_input_tokens > 0 or diff.candidate_cached_input_tokens > 0)
    ):
        b_pct = diff.baseline_cache_hit_rate * 100.0
        c_pct = diff.candidate_cache_hit_rate * 100.0
        metric_rows.append(
            f"| KV Cache Hit | {b_pct:.1f}% ({diff.baseline_cached_input_tokens:,} tok) "
            f"| {c_pct:.1f}% ({diff.candidate_cached_input_tokens:,} tok) "
            f"| {c_pct - b_pct:+.1f} pp |"
        )
    if diff.baseline_cost_usd is not None or diff.candidate_cost_usd is not None:
        b_cost = (
            f"${diff.baseline_cost_usd:.4f}{'' if diff.baseline_cost_complete else '*'}"
            if diff.baseline_cost_usd is not None
            else "n/a"
        )
        c_cost = (
            f"${diff.candidate_cost_usd:.4f}{'' if diff.candidate_cost_complete else '*'}"
            if diff.candidate_cost_usd is not None
            else "n/a"
        )
        cost_delta = "n/a"
        if (
            diff.baseline_cost_usd is not None
            and diff.candidate_cost_usd is not None
            and diff.baseline_cost_usd > 0
        ):
            pct = (
                (diff.candidate_cost_usd - diff.baseline_cost_usd) / diff.baseline_cost_usd
            ) * 100.0
            cost_delta = f"{pct:+.1f}%"
        metric_rows.append(f"| Cost (USD) | {b_cost} | {c_cost} | {cost_delta} |")
    if diff.baseline_p50_seconds is not None and diff.candidate_p50_seconds is not None:
        p50_d = (
            f"{((diff.candidate_p50_seconds - diff.baseline_p50_seconds) / diff.baseline_p50_seconds) * 100.0:+.1f}%"
            if diff.baseline_p50_seconds > 0
            else "n/a"
        )
        metric_rows.append(
            f"| Latency P50 | {diff.baseline_p50_seconds:.2f}s | {diff.candidate_p50_seconds:.2f}s | {p50_d} |"
        )
    if diff.baseline_p95_seconds is not None and diff.candidate_p95_seconds is not None:
        p95_d = (
            f"{((diff.candidate_p95_seconds - diff.baseline_p95_seconds) / diff.baseline_p95_seconds) * 100.0:+.1f}%"
            if diff.baseline_p95_seconds > 0
            else "n/a"
        )
        metric_rows.append(
            f"| Latency P95 | {diff.baseline_p95_seconds:.2f}s | {diff.candidate_p95_seconds:.2f}s | {p95_d} |"
        )
    if diff.baseline_avg_seconds is not None and diff.candidate_avg_seconds is not None:
        lat_d = f"{diff.latency_delta_pct:+.1f}%" if diff.latency_delta_pct is not None else "n/a"
        metric_rows.append(
            f"| Latency Avg | {diff.baseline_avg_seconds:.2f}s | {diff.candidate_avg_seconds:.2f}s | {lat_d} |"
        )

    if metric_rows:
        lines.extend(
            [
                "",
                "### Efficiency & Cost Summary",
                "",
                "| Metric | Baseline | Candidate | Delta |",
                "|---|---|---|---|",
                *metric_rows,
            ]
        )
    if diff.unpriced_models:
        lines.append(
            f"\n> ⚠️ Partial cost (`*`): unpriced models `{', '.join(diff.unpriced_models)}`"
        )

    if diff.gate_results:
        lines.extend(["", "### CI Regression Gates", ""])
        for gate in diff.gate_results:
            icon = "✅" if gate.passed else "❌"
            lines.append(f"- {icon} **`{gate.rule}`** — {gate.detail}")

    tag_stats = diff.tag_summary()
    if tag_stats:
        lines.extend(
            [
                "",
                "### Pass Rate by Tag",
                "",
                "| Tag | Candidate Pass | Regressed | Fixed |",
                "|---|---|---|---|",
            ]
        )
        for tag, counts in tag_stats.items():
            lines.append(
                f"| `{tag}` | {counts['passed']}/{counts['total']} "
                f"| {counts['regressed']} | {counts['fixed']} |"
            )

    lines.extend(
        [
            "",
            "| Change | Case | Baseline → Candidate | Token Δ | Latency Δ | Tool Diffs |",
            "|---|---|---|---|---|---|",
        ]
    )
    for item in diff.cases:
        changed = sum(1 for step in item.tool_diffs if step.status != "same")
        lines.append(
            f"| `{item.status}` | `{item.case_id}` | "
            f"{item.baseline_verdict or '-'} → {item.candidate_verdict or '-'} | "
            f"{item.token_delta:+,d} | {item.duration_delta_seconds:+.2f}s | "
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
        for ctx in extract_error_tool_contexts(case):
            details.append(f"tool_error(turn={ctx.turn}, {ctx.tool}): {ctx.summary}")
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
