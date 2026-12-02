"""Concise terminal summaries for ``agentrig test`` and ``agentrig diff``."""

from __future__ import annotations

from pathlib import Path

from ..schema import CaseDiff, CaseResult, DiffReport, RunReport

_MARKS = {"passed": "✓", "failed": "✗", "inconclusive": "?"}
_VERDICT_LABELS = {"passed": "PASSED", "failed": "FAILED", "inconclusive": "INCONCLUSIVE"}
_DIFF_LABELS = {
    "regressed": "REGRESSED",
    "fixed": "FIXED",
    "still_failing": "STILL FAILING",
    "unchanged_passed": "PASSED",
    "inconclusive": "INCONCLUSIVE",
    "added": "ADDED",
    "removed": "REMOVED",
}


def render_run_console(report: RunReport, *, html_report: Path | None = None) -> str:
    fw = f" ({report.framework})" if report.framework else ""
    lines = [
        f"AgentRig · target={report.target}@{report.version}{fw} · mode={report.tool_mode}",
        "",
    ]
    for case in report.cases:
        lines.append(_format_case_line(case))
        if case.error:
            lines.append(f"      └─ Error: {case.error}")
        for rule in case.failed_rules:
            prefix = f"Turn {rule.turn}: " if rule.turn else ""
            lines.append(f"      └─ Rule failed: {rule.rule}")
            if rule.detail:
                lines.append(f"         {prefix}{rule.detail}")

    tok_total = report.total_input_tokens + report.total_output_tokens
    cost_part = (
        f" · Cost: ${report.total_cost_usd:.4f}" if report.total_cost_usd is not None else ""
    )
    lines.extend(
        [
            "",
            (
                f"Verdict: {_VERDICT_LABELS[report.verdict]} "
                f"({report.count('passed')} passed, {report.count('failed')} failed, "
                f"{report.count('inconclusive')} inconclusive) · "
                f"{tok_total:,} tok{cost_part} · {report.elapsed_seconds:.2f}s · "
                f"Exit code: {report.exit_code}"
            ),
        ]
    )
    if html_report is not None:
        lines.append(f"Report:  {html_report}")
    return "\n".join(lines)


def render_diff_console(diff: DiffReport, *, html_report: Path | None = None) -> str:
    lines = [
        f"AgentRig Diff · {diff.baseline_id} ({diff.baseline_version or 'baseline'}) "
        f"-> {diff.candidate_id} ({diff.candidate_version or 'candidate'})",
        "",
    ]
    for status_group in (
        "regressed",
        "still_failing",
        "inconclusive",
        "fixed",
        "added",
        "removed",
        "unchanged_passed",
    ):
        group = [c for c in diff.cases if c.status == status_group]
        if not group:
            continue
        if status_group == "unchanged_passed":
            lines.append(f"  UNCHANGED ({len(group)} passed)")
            continue
        lines.append(f"  {_DIFF_LABELS[status_group]} ({len(group)})")
        for item in group:
            lines.extend(_format_diff_case(item))

    deltas: list[str] = []
    if diff.token_delta_pct is not None:
        deltas.append(f"Tokens: {diff.token_delta_pct:+.1f}%")
    if diff.latency_delta_pct is not None:
        deltas.append(f"Latency: {diff.latency_delta_pct:+.1f}%")
    if diff.baseline_cost_usd is not None and diff.candidate_cost_usd is not None:
        deltas.append(f"Cost: ${diff.baseline_cost_usd:.4f} -> ${diff.candidate_cost_usd:.4f}")
    delta_suffix = f" · {' · '.join(deltas)}" if deltas else ""

    lines.extend(
        [
            "",
            (
                f"Verdict: {_VERDICT_LABELS[diff.verdict]} "
                f"({diff.count('regressed')} regressed, {diff.count('fixed')} fixed, "
                f"{diff.count('still_failing')} still failing, "
                f"{diff.count('unchanged_passed')} unchanged)"
                f"{delta_suffix} · Exit code: {diff.exit_code}"
            ),
        ]
    )
    if html_report is not None:
        lines.append(f"Report:  {html_report}")
    return "\n".join(lines)


def _format_case_line(case: CaseResult) -> str:
    mark = _MARKS[case.verdict]
    label = _VERDICT_LABELS[case.verdict]
    total_calls = len(case.all_tool_calls)
    if case.sources_summary:
        src_parts = ", ".join(
            f"{count} {src}" for src, count in sorted(case.sources_summary.items())
        )
        tools_str = f"{total_calls} tools ({src_parts})"
    else:
        tools_str = f"{total_calls} tools"
    tokens = case.input_tokens + case.output_tokens
    tok_str = f"  {tokens:,} tok" if tokens else ""
    return (
        f"  {mark} {case.case_id:<24} {label:<12} {tools_str:<26} "
        f"{case.duration_seconds:.2f}s{tok_str}"
    )


def _format_diff_case(item: CaseDiff) -> list[str]:
    mark = (
        "✗"
        if item.status in {"regressed", "still_failing"}
        else ("?" if item.status == "inconclusive" else "✓")
    )
    pair = f"{(item.baseline_verdict or '-').upper()} -> {(item.candidate_verdict or '-').upper()}"
    out = [f"    {mark} {item.case_id:<24} {pair}"]
    for rule in item.failed_rules[:3]:
        out.append(f"        └─ {rule.rule}: {rule.detail}")
    changed_steps = [s for s in item.tool_diffs if s.status != "same"]
    for step in changed_steps[:3]:
        note = step.note or f"{step.baseline_tool or '-'} -> {step.candidate_tool or '-'}"
        out.append(f"        └─ Step {step.step} [{step.status}]: {note}")
    return out
