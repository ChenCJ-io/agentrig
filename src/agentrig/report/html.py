"""Self-contained single-file offline HTML report generator (zero external assets)."""

from __future__ import annotations

import html
import json
from typing import Any

from ..schema import CaseDiff, CaseResult, DiffReport, RunReport

_CSS = """
:root {
  --bg: #0b0f17; --card: #121826; --card2: #182032; --border: #253047;
  --text: #e6edf7; --muted: #93a4be; --pass: #22c55e; --fail: #ef4444;
  --warn: #f59e0b; --info: #38bdf8; --accent: #818cf8;
}
* { box-sizing: border-box; }
body { margin: 0; font: 14px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: var(--bg); color: var(--text); }
.wrap { max-width: 1120px; margin: 0 auto; padding: 28px 20px 64px; }
header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
  gap: 16px; border-bottom: 1px solid var(--border); padding-bottom: 18px; margin-bottom: 20px; }
h1 { margin: 0; font-size: 20px; font-weight: 700; letter-spacing: -0.01em; }
.meta { color: var(--muted); font-size: 13px; margin-top: 4px; }
.badge { display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px;
  border-radius: 999px; font-weight: 600; font-size: 12px; text-transform: uppercase; }
.b-passed, .b-fixed { background: rgba(34,197,94,.16); color: var(--pass); border: 1px solid rgba(34,197,94,.35); }
.b-failed, .b-regressed, .b-still_failing { background: rgba(239,68,68,.16); color: var(--fail); border: 1px solid rgba(239,68,68,.35); }
.b-inconclusive { background: rgba(245,158,11,.16); color: var(--warn); border: 1px solid rgba(245,158,11,.35); }
.b-neutral, .b-unchanged_passed, .b-added, .b-removed { background: rgba(147,164,190,.12); color: var(--muted); border: 1px solid var(--border); }
.b-replay { background: rgba(56,189,248,.14); color: var(--info); }
.b-simulated { background: rgba(129,140,248,.18); color: var(--accent); }
.b-live { background: rgba(34,197,94,.14); color: var(--pass); }
.b-observed { background: rgba(20,184,166,.16); color: #2dd4bf; }
.b-blocked, .b-error { background: rgba(239,68,68,.18); color: var(--fail); }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 20px; }
.stat { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; }
.stat .k { color: var(--muted); font-size: 12px; }
.stat .v { font-size: 20px; font-weight: 700; margin-top: 2px; }
.filters { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; }
.filters button { background: var(--card); color: var(--text); border: 1px solid var(--border);
  border-radius: 8px; padding: 6px 12px; cursor: pointer; font-size: 13px; }
.filters button.active { border-color: var(--info); color: var(--info); background: rgba(56,189,248,.1); }
details.case { background: var(--card); border: 1px solid var(--border); border-radius: 10px;
  margin-bottom: 12px; overflow: hidden; }
details.case[data-status="failed"], details.case[data-status="regressed"] { border-color: rgba(239,68,68,.45); }
details.case > summary { list-style: none; cursor: pointer; padding: 14px 16px;
  display: flex; align-items: center; justify-content: space-between; gap: 12px; }
details.case > summary::-webkit-details-marker { display: none; }
.case-title { display: flex; align-items: center; gap: 10px; font-weight: 600; }
.case-body { border-top: 1px solid var(--border); padding: 14px 16px; background: #0e1420; }
.section-h { font-size: 12px; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); margin: 12px 0 8px; }
.section-h:first-child { margin-top: 0; }
.rule { display: flex; gap: 10px; padding: 8px 10px; border-radius: 8px; margin-bottom: 6px; background: var(--card2); }
.rule.fail { border-left: 3px solid var(--fail); }
.rule.pass { border-left: 3px solid var(--pass); }
.turn { border: 1px solid var(--border); border-radius: 8px; padding: 12px; margin-bottom: 10px; background: var(--card); }
.msg-u { color: #cbd5e1; margin-bottom: 8px; }
.msg-a { color: var(--text); background: var(--card2); padding: 10px 12px; border-radius: 8px; white-space: pre-wrap; margin-top: 8px; }
.call { border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; margin: 6px 0; background: #0b101b; }
.call-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; }
pre { margin: 6px 0 0; padding: 8px 10px; background: #080c14; border-radius: 6px;
  overflow-x: auto; font: 12px/1.45 ui-monospace, SFMono-Regular, Menlo, monospace; color: #cbd5e1; }
table.diff { width: 100%; border-collapse: collapse; font-size: 13px; }
table.diff th, table.diff td { border: 1px solid var(--border); padding: 8px 10px; vertical-align: top; text-align: left; }
table.diff th { background: var(--card2); color: var(--muted); }
tr.d-changed td { background: rgba(245,158,11,.08); }
tr.d-added td { background: rgba(34,197,94,.08); }
tr.d-removed td { background: rgba(239,68,68,.08); }
"""

_JS = """
document.querySelectorAll('.filters button').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.filters button').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    const f = btn.dataset.filter;
    document.querySelectorAll('details.case').forEach(el => {
      el.style.display = (f === 'all' || el.dataset.status === f) ? '' : 'none';
    });
  });
});
"""


def render_run_html(report: RunReport) -> str:
    """Render a self-contained single-file HTML report with failed cases pinned to the top."""

    ordered = sorted(
        report.cases,
        key=lambda c: (
            0 if c.verdict == "failed" else 1 if c.verdict == "inconclusive" else 2,
            c.case_id,
        ),
    )
    total_tokens = report.total_input_tokens + report.total_output_tokens
    cost_text = f"${report.total_cost_usd:.4f}" if report.total_cost_usd is not None else "n/a"
    verdict_badge = f'<span class="badge b-{_e(report.verdict)}">{_e(report.verdict)} · exit {report.exit_code}</span>'

    cards = "".join(
        [
            _stat("Passed", str(report.count("passed"))),
            _stat("Failed", str(report.count("failed"))),
            _stat("Inconclusive", str(report.count("inconclusive"))),
            _stat("Tokens", f"{total_tokens:,}"),
            _stat("Cost", cost_text),
            _stat("Duration", f"{report.elapsed_seconds:.2f}s"),
        ]
    )
    filters = (
        '<div class="filters">'
        f'<button class="active" data-filter="all">All ({len(ordered)})</button>'
        f'<button data-filter="failed">Failed ({report.count("failed")})</button>'
        f'<button data-filter="inconclusive">Inconclusive ({report.count("inconclusive")})</button>'
        f'<button data-filter="passed">Passed ({report.count("passed")})</button>'
        "</div>"
    )
    body = "".join(_render_case_card(case) for case in ordered)
    subtitle = (
        f"Target: {_e(report.target)}@{_e(report.version)} · "
        f"Framework: {_e(report.framework or 'unknown')} · "
        f"Mode: {_e(report.tool_mode)} · Run: {_e(report.run_id)}"
    )
    return _wrap_page(
        title=f"AgentRig Report — {report.target} ({report.verdict.upper()})",
        heading="AgentRig Regression Report",
        subtitle=subtitle,
        verdict_badge=verdict_badge,
        content=f'<div class="stats">{cards}</div>{filters}{body}',
    )


def render_diff_html(diff: DiffReport) -> str:
    """Render a self-contained single-file A/B comparison HTML report."""

    rank = {
        "regressed": 0,
        "still_failing": 1,
        "inconclusive": 2,
        "fixed": 3,
        "added": 4,
        "removed": 5,
        "unchanged_passed": 6,
    }
    ordered = sorted(diff.cases, key=lambda c: (rank.get(c.status, 9), c.case_id))
    verdict_badge = f'<span class="badge b-{_e(diff.verdict)}">{_e(diff.verdict)} · exit {diff.exit_code}</span>'
    tok_delta = f"{diff.token_delta_pct:+.1f}%" if diff.token_delta_pct is not None else "n/a"
    lat_delta = f"{diff.latency_delta_pct:+.1f}%" if diff.latency_delta_pct is not None else "n/a"

    cards = "".join(
        [
            _stat("Regressed", str(diff.count("regressed"))),
            _stat("Fixed", str(diff.count("fixed"))),
            _stat("Still Failing", str(diff.count("still_failing"))),
            _stat("Unchanged Passed", str(diff.count("unchanged_passed"))),
            _stat("Token Delta", tok_delta),
            _stat("Latency Delta", lat_delta),
        ]
    )
    filters = (
        '<div class="filters">'
        f'<button class="active" data-filter="all">All ({len(ordered)})</button>'
        f'<button data-filter="regressed">Regressed ({diff.count("regressed")})</button>'
        f'<button data-filter="fixed">Fixed ({diff.count("fixed")})</button>'
        f'<button data-filter="still_failing">Still Failing ({diff.count("still_failing")})</button>'
        f'<button data-filter="unchanged_passed">Unchanged ({diff.count("unchanged_passed")})</button>'
        "</div>"
    )
    body = "".join(_render_diff_card(item) for item in ordered)
    subtitle = (
        f"Baseline: {_e(diff.baseline_id)} ({_e(diff.baseline_version or 'baseline')}) → "
        f"Candidate: {_e(diff.candidate_id)} ({_e(diff.candidate_version or 'candidate')})"
    )
    return _wrap_page(
        title=f"AgentRig Diff — {diff.verdict.upper()}",
        heading="AgentRig A/B Regression Diff",
        subtitle=subtitle,
        verdict_badge=verdict_badge,
        content=f'<div class="stats">{cards}</div>{filters}{body}',
    )


def _render_case_card(case: CaseResult) -> str:
    open_attr = " open" if case.verdict != "passed" else ""
    sources = " ".join(
        f'<span class="badge b-{_e(src)}">{count} {_e(src)}</span>'
        for src, count in sorted(case.sources_summary.items())
    )
    rules_html = ""
    if case.error:
        rules_html += (
            f'<div class="rule fail"><strong>Execution Error</strong>'
            f"<span>{_e(case.error)}</span></div>"
        )
    for rule in sorted(case.rules, key=lambda r: (r.passed, r.rule)):
        cls = "pass" if rule.passed else "fail"
        icon = "✓" if rule.passed else "✗"
        turn_tag = f" (Turn {rule.turn})" if rule.turn else ""
        rules_html += (
            f'<div class="rule {cls}"><strong>{icon} {_e(rule.rule)}{turn_tag}</strong>'
            f'<span style="color:var(--muted)">{_e(rule.detail)}</span></div>'
        )
    if not rules_html:
        rules_html = '<div class="meta">No assertions declared (execution succeeded).</div>'

    turns_html = ""
    for turn in case.turns:
        calls_html = ""
        for call in turn.tool_calls:
            args_json = _pretty_json(call.arguments)
            res_json = _pretty_json(call.error if call.error else call.result)
            calls_html += (
                '<div class="call">'
                '<div class="call-head">'
                f"<strong>{_e(call.tool)}</strong>"
                f'<span class="badge b-{_e(call.source)}">{_e(call.source)}</span>'
                f'<span class="badge b-neutral">risk: {_e(call.risk)}</span>'
                "</div>"
                f"<pre>args: {_e(args_json)}\n{'error' if call.error else 'result'}: {_e(res_json)}</pre>"
                "</div>"
            )
        turns_html += (
            '<div class="turn">'
            f'<div class="msg-u"><strong>Turn {turn.turn} User:</strong> {_e(turn.user_message)}</div>'
            f"{calls_html}"
            f'<div class="msg-a"><strong>Assistant:</strong> {_e(turn.assistant_message)}</div>'
            "</div>"
        )

    return (
        f'<details class="case" data-status="{_e(case.verdict)}"{open_attr}>'
        "<summary>"
        f'<div class="case-title"><span class="badge b-{_e(case.verdict)}">{_e(case.verdict)}</span>'
        f"<span>{_e(case.case_id)}</span>"
        f'<span style="color:var(--muted);font-weight:400">{_e(case.name)}</span></div>'
        f'<div style="display:flex;gap:8px;align-items:center">{sources}'
        f'<span class="meta">{case.duration_seconds:.2f}s</span></div>'
        "</summary>"
        '<div class="case-body">'
        '<div class="section-h">Assertions & Verdict</div>'
        f"{rules_html}"
        '<div class="section-h">Trajectory</div>'
        f"{turns_html}"
        "</div></details>"
    )


def _render_diff_card(item: CaseDiff) -> str:
    open_attr = " open" if item.status in {"regressed", "still_failing", "inconclusive"} else ""
    rows = ""
    for step in item.tool_diffs:
        b_col = (
            f"<strong>{_e(step.baseline_tool)}</strong><pre>{_e(_pretty_json(step.baseline_args))}</pre>"
            if step.baseline_tool
            else '<span class="meta">—</span>'
        )
        c_col = (
            f"<strong>{_e(step.candidate_tool)}</strong><pre>{_e(_pretty_json(step.candidate_args))}</pre>"
            if step.candidate_tool
            else '<span class="meta">—</span>'
        )
        rows += (
            f'<tr class="d-{_e(step.status)}">'
            f"<td>{step.step}</td>"
            f'<td><span class="badge b-neutral">{_e(step.status)}</span></td>'
            f"<td>{b_col}</td><td>{c_col}</td>"
            "</tr>"
        )
    table = (
        '<table class="diff"><thead><tr><th>#</th><th>Status</th>'
        "<th>Baseline</th><th>Candidate</th></tr></thead>"
        f"<tbody>{rows or '<tr><td colspan="4" class="meta">No tool calls</td></tr>'}</tbody></table>"
    )
    rules_html = "".join(
        f'<div class="rule fail"><strong>✗ {_e(r.rule)}</strong>'
        f'<span style="color:var(--muted)">{_e(r.detail)}</span></div>'
        for r in item.failed_rules
    )
    pair = f"{item.baseline_verdict or '-'} → {item.candidate_verdict or '-'}"
    return (
        f'<details class="case" data-status="{_e(item.status)}"{open_attr}>'
        "<summary>"
        f'<div class="case-title"><span class="badge b-{_e(item.status)}">{_e(item.status)}</span>'
        f"<span>{_e(item.case_id)}</span>"
        f'<span style="color:var(--muted);font-weight:400">{_e(item.name)}</span></div>'
        f'<div class="meta">{_e(pair)} · {item.token_delta:+d} tok</div>'
        "</summary>"
        '<div class="case-body">'
        + (f'<div class="section-h">Failed Rules</div>{rules_html}' if rules_html else "")
        + '<div class="section-h">Tool Trajectory Diff</div>'
        + table
        + '<div class="section-h">Final Outputs</div>'
        + '<table class="diff"><thead><tr><th>Baseline Output</th><th>Candidate Output</th></tr></thead>'
        + f"<tbody><tr><td><pre>{_e(item.baseline_output)}</pre></td>"
        + f"<td><pre>{_e(item.candidate_output)}</pre></td></tr></tbody></table>"
        + "</div></details>"
    )


def _wrap_page(*, title: str, heading: str, subtitle: str, verdict_badge: str, content: str) -> str:
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{_e(title)}</title><style>{_CSS}</style></head><body>"
        '<div class="wrap"><header>'
        f"<div><h1>{_e(heading)}</h1><div class='meta'>{subtitle}</div></div>"
        f"<div>{verdict_badge}</div></header>{content}</div>"
        f"<script>{_JS}</script></body></html>"
    )


def _stat(label: str, value: str) -> str:
    return (
        f'<div class="stat"><div class="k">{_e(label)}</div><div class="v">{_e(value)}</div></div>'
    )


def _pretty_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except Exception:
        return repr(value)


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)
