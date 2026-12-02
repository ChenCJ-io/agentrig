"""A/B run comparison and step-by-step tool trajectory alignment."""

from __future__ import annotations

import difflib
from typing import Literal

from ..schema import (
    CaseDiff,
    CaseResult,
    DiffReport,
    RunReport,
    ToolCallRecord,
    ToolStepDiff,
    Verdict,
)


def compare_runs(baseline: RunReport, candidate: RunReport) -> DiffReport:
    """Compare *baseline* and *candidate* runs to detect behavioral regressions."""

    base_map = {case.case_id: case for case in baseline.cases}
    cand_map = {case.case_id: case for case in candidate.cases}
    all_ids = list(dict.fromkeys([*base_map.keys(), *cand_map.keys()]))

    diffs: list[CaseDiff] = []
    for case_id in all_ids:
        base_case = base_map.get(case_id)
        cand_case = cand_map.get(case_id)
        diffs.append(_diff_case(case_id, base_case, cand_case))

    verdict, exit_code = _diff_verdict(diffs)

    base_tokens = baseline.total_input_tokens + baseline.total_output_tokens
    cand_tokens = candidate.total_input_tokens + candidate.total_output_tokens
    token_delta_pct = _pct_change(base_tokens, cand_tokens)
    latency_delta_pct = _pct_change(baseline.elapsed_seconds, candidate.elapsed_seconds)

    return DiffReport(
        baseline_id=baseline.run_id,
        candidate_id=candidate.run_id,
        baseline_version=baseline.version,
        candidate_version=candidate.version,
        verdict=verdict,
        exit_code=exit_code,
        cases=diffs,
        token_delta_pct=token_delta_pct,
        latency_delta_pct=latency_delta_pct,
        baseline_cost_usd=baseline.total_cost_usd,
        candidate_cost_usd=candidate.total_cost_usd,
    )


def align_tool_calls(
    baseline_calls: list[ToolCallRecord],
    candidate_calls: list[ToolCallRecord],
) -> list[ToolStepDiff]:
    """Align two sequences of tool calls step by step using SequenceMatcher."""

    base_names = [call.tool for call in baseline_calls]
    cand_names = [call.tool for call in candidate_calls]
    matcher = difflib.SequenceMatcher(a=base_names, b=cand_names, autojunk=False)
    steps: list[ToolStepDiff] = []
    step_no = 0

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for b_call, c_call in zip(baseline_calls[i1:i2], candidate_calls[j1:j2], strict=True):
                step_no += 1
                args_same = b_call.arguments == c_call.arguments
                steps.append(
                    ToolStepDiff(
                        step=step_no,
                        status="same" if args_same else "changed",
                        baseline_tool=b_call.tool,
                        candidate_tool=c_call.tool,
                        baseline_args=b_call.arguments,
                        candidate_args=c_call.arguments,
                        baseline_source=b_call.source,
                        candidate_source=c_call.source,
                        note="" if args_same else "arguments changed",
                    )
                )
        elif tag == "replace":
            span = max(i2 - i1, j2 - j1)
            for offset in range(span):
                step_no += 1
                b_opt = baseline_calls[i1 + offset] if i1 + offset < i2 else None
                c_opt = candidate_calls[j1 + offset] if j1 + offset < j2 else None
                steps.append(
                    ToolStepDiff(
                        step=step_no,
                        status="changed"
                        if (b_opt and c_opt)
                        else ("removed" if b_opt else "added"),
                        baseline_tool=b_opt.tool if b_opt else None,
                        candidate_tool=c_opt.tool if c_opt else None,
                        baseline_args=b_opt.arguments if b_opt else None,
                        candidate_args=c_opt.arguments if c_opt else None,
                        baseline_source=b_opt.source if b_opt else None,
                        candidate_source=c_opt.source if c_opt else None,
                        note=(
                            f"replaced `{b_opt.tool}` with `{c_opt.tool}`"
                            if (b_opt and c_opt)
                            else ""
                        ),
                    )
                )
        elif tag == "delete":
            for b_call in baseline_calls[i1:i2]:
                step_no += 1
                steps.append(
                    ToolStepDiff(
                        step=step_no,
                        status="removed",
                        baseline_tool=b_call.tool,
                        baseline_args=b_call.arguments,
                        baseline_source=b_call.source,
                        note=f"removed `{b_call.tool}`",
                    )
                )
        elif tag == "insert":
            for c_call in candidate_calls[j1:j2]:
                step_no += 1
                steps.append(
                    ToolStepDiff(
                        step=step_no,
                        status="added",
                        candidate_tool=c_call.tool,
                        candidate_args=c_call.arguments,
                        candidate_source=c_call.source,
                        note=f"added `{c_call.tool}`",
                    )
                )
    return steps


def _diff_case(
    case_id: str,
    base: CaseResult | None,
    cand: CaseResult | None,
) -> CaseDiff:
    if base is None and cand is not None:
        return CaseDiff(
            case_id=case_id,
            name=cand.name,
            status="added"
            if cand.verdict == "passed"
            else ("inconclusive" if cand.verdict == "inconclusive" else "still_failing"),
            baseline_verdict=None,
            candidate_verdict=cand.verdict,
            candidate_output=_last_output(cand),
            failed_rules=cand.failed_rules,
            tool_diffs=align_tool_calls([], cand.all_tool_calls),
            token_delta=cand.input_tokens + cand.output_tokens,
            duration_delta_seconds=cand.duration_seconds,
        )
    if cand is None and base is not None:
        return CaseDiff(
            case_id=case_id,
            name=base.name,
            status="removed",
            baseline_verdict=base.verdict,
            candidate_verdict=None,
            baseline_output=_last_output(base),
            tool_diffs=align_tool_calls(base.all_tool_calls, []),
            token_delta=-(base.input_tokens + base.output_tokens),
            duration_delta_seconds=-base.duration_seconds,
        )
    assert base is not None and cand is not None
    status = _classify_pair(base.verdict, cand.verdict)
    base_tok = base.input_tokens + base.output_tokens
    cand_tok = cand.input_tokens + cand.output_tokens
    return CaseDiff(
        case_id=case_id,
        name=cand.name or base.name,
        status=status,
        baseline_verdict=base.verdict,
        candidate_verdict=cand.verdict,
        baseline_output=_last_output(base),
        candidate_output=_last_output(cand),
        failed_rules=cand.failed_rules,
        tool_diffs=align_tool_calls(base.all_tool_calls, cand.all_tool_calls),
        token_delta=cand_tok - base_tok,
        duration_delta_seconds=round(cand.duration_seconds - base.duration_seconds, 4),
    )


def _classify_pair(
    base: Verdict, cand: Verdict
) -> Literal["regressed", "fixed", "still_failing", "unchanged_passed", "inconclusive"]:
    if cand == "inconclusive" or base == "inconclusive":
        return "inconclusive"
    if base == "passed" and cand == "failed":
        return "regressed"
    if base == "failed" and cand == "passed":
        return "fixed"
    if base == "failed" and cand == "failed":
        return "still_failing"
    return "unchanged_passed"


def _diff_verdict(diffs: list[CaseDiff]) -> tuple[Verdict, Literal[0, 2, 3]]:
    if not diffs:
        return "inconclusive", 3
    if any(d.status in {"regressed", "still_failing"} for d in diffs):
        return "failed", 2
    if any(d.status == "inconclusive" for d in diffs):
        return "inconclusive", 3
    return "passed", 0


def _last_output(case: CaseResult) -> str:
    return case.turns[-1].assistant_message if case.turns else ""


def _pct_change(before: float, after: float) -> float | None:
    if before <= 0:
        return None
    return round(((after - before) / before) * 100.0, 1)
