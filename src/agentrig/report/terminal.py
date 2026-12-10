"""Concise terminal summaries for ``agentrig test`` and ``agentrig diff``."""

from __future__ import annotations

from pathlib import Path

from ..schema import CaseDiff, CaseResult, DiffReport, RunReport
from .diagnostics import extract_error_tool_contexts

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
        if case.verdict != "passed":
            for ctx in extract_error_tool_contexts(case):
                lines.append(
                    f"      └─ Tool error context (Turn {ctx.turn}, {ctx.tool}): {ctx.summary}"
                )

    tok_total = report.total_input_tokens + report.total_output_tokens
    cost_part = _format_cost_part(
        report.total_cost_usd,
        complete=report.cost_complete,
        unpriced=report.unpriced_models,
    )
    cache_part = (
        f" · Cache: {report.cache_hit_rate * 100:.1f}%"
        if (report.cache_hit_rate is not None and report.total_cached_input_tokens > 0)
        else ""
    )
    avg_s, p50_s, p95_s = report.latency_stats()
    lat_part = (
        f" · Avg/P50/P95: {avg_s:.2f}s/{p50_s:.2f}s/{p95_s:.2f}s"
        if (
            len(report.cases) >= 2 and avg_s is not None and p50_s is not None and p95_s is not None
        )
        else ""
    )

    lines.extend(
        [
            "",
            (
                f"Verdict: {_VERDICT_LABELS[report.verdict]} "
                f"({report.count('passed')} passed, {report.count('failed')} failed, "
                f"{report.count('inconclusive')} inconclusive) · "
                f"{tok_total:,} tok{cache_part}{cost_part} · {report.elapsed_seconds:.2f}s"
                f"{lat_part} · Exit code: {report.exit_code}"
            ),
        ]
    )
    if report.unpriced_models:
        lines.append(
            f"Note:    Partial cost (unpriced models: {', '.join(report.unpriced_models)})"
        )
    repeat_stats = report.repeat_summary()
    if repeat_stats is not None:
        k = repeat_stats["attempts"]
        total = repeat_stats["total"]
        lines.append(
            f"Repeat:  k={k} · pass@{k}={repeat_stats['pass_at_k']}/{total} · "
            f"pass^{k}={repeat_stats['pass_all_k']}/{total} · flaky={repeat_stats['flaky']}"
        )
    tag_stats = report.tag_summary()
    if tag_stats:
        tag_parts = " · ".join(
            f"{tag} {counts['passed']}/{counts['total']}" for tag, counts in tag_stats.items()
        )
        lines.append(f"Tags:    {tag_parts}")
    if html_report is not None:
        lines.append(f"Report:  {html_report}")
    return "\n".join(lines)


def render_diff_console(diff: DiffReport, *, html_report: Path | None = None) -> str:
    compared_note = (
        f" · {diff.compared_cases} common case(s)"
        if diff.compared_cases and diff.compared_cases != len(diff.cases)
        else ""
    )
    lines = [
        f"AgentRig Diff · {diff.baseline_id} ({diff.baseline_version or 'baseline'}) "
        f"-> {diff.candidate_id} ({diff.candidate_version or 'candidate'}){compared_note}",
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

    if diff.gate_results:
        lines.append("")
        lines.append("  CI GATES")
        for gate in diff.gate_results:
            mark = "✓" if gate.passed else "✗"
            lines.append(f"    {mark} {gate.rule} ({gate.detail})")

    deltas: list[str] = []
    if diff.token_delta_pct is not None:
        deltas.append(f"Tokens: {diff.token_delta_pct:+.1f}%")
    if (
        diff.baseline_cache_hit_rate is not None
        and diff.candidate_cache_hit_rate is not None
        and (diff.baseline_cached_input_tokens > 0 or diff.candidate_cached_input_tokens > 0)
    ):
        deltas.append(
            f"Cache: {diff.baseline_cache_hit_rate * 100:.1f}% -> "
            f"{diff.candidate_cache_hit_rate * 100:.1f}%"
        )
    if diff.latency_delta_pct is not None:
        deltas.append(f"Latency: {diff.latency_delta_pct:+.1f}%")
    if diff.baseline_p50_seconds is not None and diff.candidate_p50_seconds is not None:
        deltas.append(f"P50: {diff.baseline_p50_seconds:.2f}s -> {diff.candidate_p50_seconds:.2f}s")
    if diff.baseline_p95_seconds is not None and diff.candidate_p95_seconds is not None:
        deltas.append(f"P95: {diff.baseline_p95_seconds:.2f}s -> {diff.candidate_p95_seconds:.2f}s")
    if diff.baseline_cost_usd is not None and diff.candidate_cost_usd is not None:
        b_star = "" if diff.baseline_cost_complete else "*"
        c_star = "" if diff.candidate_cost_complete else "*"
        deltas.append(
            f"Cost: ${diff.baseline_cost_usd:.4f}{b_star} -> ${diff.candidate_cost_usd:.4f}{c_star}"
        )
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
    if diff.unpriced_models:
        lines.append(f"Note:    Partial cost (unpriced models: {', '.join(diff.unpriced_models)})")
    tag_stats = diff.tag_summary()
    if tag_stats:
        tag_parts = " · ".join(
            f"{tag} {counts['passed']}/{counts['total']}" for tag, counts in tag_stats.items()
        )
        lines.append(f"Tags:    {tag_parts}")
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
    badges: list[str] = []
    if case.attempts > 1 and case.passed_attempts is not None:
        tag = "flaky " if case.flaky else ""
        badges.append(f"[{tag}{case.passed_attempts}/{case.attempts}]")
    if case.retried:
        badges.append(f"[retried x{case.retry_count}]")
    if case.unpriced_models:
        badges.append("[partial cost]")
    badge_str = f"  {' '.join(badges)}" if badges else ""
    return (
        f"  {mark} {case.case_id:<24} {label:<12} {tools_str:<26} "
        f"{case.duration_seconds:.2f}s{tok_str}{badge_str}"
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


def _format_cost_part(
    cost_usd: float | None,
    *,
    complete: bool,
    unpriced: list[str],
) -> str:
    if cost_usd is None:
        return ""
    suffix = "*" if (not complete or unpriced) else ""
    return f" · Cost: ${cost_usd:.4f}{suffix}"
