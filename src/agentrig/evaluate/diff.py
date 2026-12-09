"""A/B run comparison, step-by-step tool trajectory alignment, and CI regression gates."""

from __future__ import annotations

import difflib
from typing import Literal

from ..schema import (
    CaseDiff,
    CaseResult,
    DiffGates,
    DiffReport,
    RuleResult,
    RunReport,
    ToolCallRecord,
    ToolStepDiff,
    Verdict,
    latency_stats_for_cases,
)


def compare_runs(
    baseline: RunReport,
    candidate: RunReport,
    *,
    gates: DiffGates | None = None,
) -> DiffReport:
    """Compare *baseline* and *candidate* runs to detect behavioral & efficiency regressions.

    Aggregate token, cost, cache-hit-rate, and latency deltas are computed strictly over
    overlapping cases present in both runs (apples-to-apples), falling back to full-run
    totals only when runs have no overlapping case IDs.
    """

    base_map = {case.case_id: case for case in baseline.cases}
    cand_map = {case.case_id: case for case in candidate.cases}
    all_ids = list(dict.fromkeys([*base_map.keys(), *cand_map.keys()]))
    common_ids = [cid for cid in all_ids if cid in base_map and cid in cand_map]

    diffs: list[CaseDiff] = []
    for case_id in all_ids:
        base_case = base_map.get(case_id)
        cand_case = cand_map.get(case_id)
        diffs.append(_diff_case(case_id, base_case, cand_case))

    base_scope = [base_map[cid] for cid in common_ids] if common_ids else list(baseline.cases)
    cand_scope = [cand_map[cid] for cid in common_ids] if common_ids else list(candidate.cases)

    base_in, base_out, base_cached = _scope_tokens(base_scope, baseline)
    cand_in, cand_out, cand_cached = _scope_tokens(cand_scope, candidate)
    base_tokens = base_in + base_out
    cand_tokens = cand_in + cand_out
    token_delta_pct = _pct_change(base_tokens, cand_tokens)

    base_avg, base_p50, base_p95 = latency_stats_for_cases(base_scope)
    cand_avg, cand_p50, cand_p95 = latency_stats_for_cases(cand_scope)

    base_dur_sum = sum(c.duration_seconds for c in base_scope)
    cand_dur_sum = sum(c.duration_seconds for c in cand_scope)
    latency_delta_pct = (
        _pct_change(base_dur_sum, cand_dur_sum)
        if base_dur_sum > 0
        else _pct_change(baseline.elapsed_seconds, candidate.elapsed_seconds)
    )

    base_cost, base_cost_complete, base_unpriced = _scope_cost(base_scope, baseline)
    cand_cost, cand_cost_complete, cand_unpriced = _scope_cost(cand_scope, candidate)
    unpriced_models = sorted({*base_unpriced, *cand_unpriced})

    base_cache_rate = (base_cached / base_in) if base_in > 0 else None
    cand_cache_rate = (cand_cached / cand_in) if cand_in > 0 else None

    gate_results = _evaluate_diff_gates(
        gates=gates,
        candidate_cases=cand_scope,
        token_delta_pct=token_delta_pct,
        base_cost=base_cost,
        cand_cost=cand_cost,
        cand_cost_complete=cand_cost_complete,
        unpriced_models=cand_unpriced,
        cand_cache_rate=cand_cache_rate,
        base_p95=base_p95,
        cand_p95=cand_p95,
    )
    verdict, exit_code = _diff_verdict(diffs, gate_results)

    return DiffReport(
        baseline_id=baseline.run_id,
        candidate_id=candidate.run_id,
        baseline_version=baseline.version,
        candidate_version=candidate.version,
        verdict=verdict,
        exit_code=exit_code,
        cases=diffs,
        compared_cases=len(common_ids),
        token_delta_pct=token_delta_pct,
        latency_delta_pct=latency_delta_pct,
        baseline_cost_usd=base_cost,
        candidate_cost_usd=cand_cost,
        baseline_cost_complete=base_cost_complete,
        candidate_cost_complete=cand_cost_complete,
        unpriced_models=unpriced_models,
        baseline_input_tokens=base_in,
        candidate_input_tokens=cand_in,
        baseline_cached_input_tokens=base_cached,
        candidate_cached_input_tokens=cand_cached,
        baseline_output_tokens=base_out,
        candidate_output_tokens=cand_out,
        baseline_cache_hit_rate=base_cache_rate,
        candidate_cache_hit_rate=cand_cache_rate,
        baseline_avg_seconds=base_avg,
        candidate_avg_seconds=cand_avg,
        baseline_p50_seconds=base_p50,
        candidate_p50_seconds=cand_p50,
        baseline_p95_seconds=base_p95,
        candidate_p95_seconds=cand_p95,
        gate_results=gate_results,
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
            tags=list(cand.tags),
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
            tags=list(base.tags),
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
    tags = list(cand.tags) if cand.tags else list(base.tags)
    return CaseDiff(
        case_id=case_id,
        name=cand.name or base.name,
        tags=tags,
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


def _diff_verdict(
    diffs: list[CaseDiff],
    gate_results: list[RuleResult] | None = None,
) -> tuple[Verdict, Literal[0, 2, 3]]:
    if not diffs:
        return "inconclusive", 3
    if any(d.status in {"regressed", "still_failing"} for d in diffs):
        return "failed", 2
    if any(not g.passed for g in (gate_results or [])):
        return "failed", 2
    if any(d.status == "inconclusive" for d in diffs):
        return "inconclusive", 3
    return "passed", 0


def _scope_tokens(cases: list[CaseResult], report: RunReport) -> tuple[int, int, int]:
    inp = sum(c.input_tokens for c in cases)
    out = sum(c.output_tokens for c in cases)
    cached = sum(c.cached_input_tokens for c in cases)
    if inp == 0 and out == 0 and len(cases) == len(report.cases):
        return (
            report.total_input_tokens,
            report.total_output_tokens,
            report.total_cached_input_tokens,
        )
    return inp, out, cached


def _scope_cost(
    cases: list[CaseResult],
    report: RunReport,
) -> tuple[float | None, bool, list[str]]:
    costs = [c.cost_usd for c in cases if c.cost_usd is not None]
    unpriced = sorted({m for c in cases for m in c.unpriced_models})
    if not costs and len(cases) == len(report.cases) and report.total_cost_usd is not None:
        return report.total_cost_usd, report.cost_complete, sorted(set(report.unpriced_models))
    total_cost = round(sum(costs), 8) if costs else None
    has_tokens = any((c.input_tokens + c.output_tokens) > 0 for c in cases)
    complete = (
        bool(cases)
        and all(c.cost_complete for c in cases)
        and not unpriced
        and (total_cost is not None or not has_tokens)
        and (len(costs) == len(cases) or not has_tokens)
    )
    return total_cost, complete, unpriced


def _evaluate_diff_gates(
    *,
    gates: DiffGates | None,
    candidate_cases: list[CaseResult],
    token_delta_pct: float | None,
    base_cost: float | None,
    cand_cost: float | None,
    cand_cost_complete: bool,
    unpriced_models: list[str],
    cand_cache_rate: float | None,
    base_p95: float | None,
    cand_p95: float | None,
) -> list[RuleResult]:
    if gates is None:
        return []
    results: list[RuleResult] = []

    if gates.max_token_increase_pct is not None:
        if token_delta_pct is None:
            results.append(
                RuleResult(
                    rule=f"gate: max_token_increase_pct <= {gates.max_token_increase_pct:g}%",
                    passed=False,
                    detail="baseline token count is zero; cannot evaluate token delta",
                )
            )
        else:
            passed = token_delta_pct <= gates.max_token_increase_pct
            results.append(
                RuleResult(
                    rule=f"gate: max_token_increase_pct <= {gates.max_token_increase_pct:g}%",
                    passed=passed,
                    detail=f"actual token delta {token_delta_pct:+.1f}%",
                )
            )

    if gates.max_cost_increase_pct is not None:
        if base_cost is None or cand_cost is None or base_cost <= 0:
            results.append(
                RuleResult(
                    rule=f"gate: max_cost_increase_pct <= {gates.max_cost_increase_pct:g}%",
                    passed=False,
                    detail="cost unavailable (configure pricing table to enforce cost gate)",
                )
            )
        else:
            cost_delta_pct = _pct_change(base_cost, cand_cost)
            assert cost_delta_pct is not None
            if cost_delta_pct > gates.max_cost_increase_pct:
                results.append(
                    RuleResult(
                        rule=f"gate: max_cost_increase_pct <= {gates.max_cost_increase_pct:g}%",
                        passed=False,
                        detail=(
                            f"actual cost delta {cost_delta_pct:+.1f}% "
                            f"(${base_cost:.4f} -> ${cand_cost:.4f})"
                        ),
                    )
                )
            elif not cand_cost_complete:
                missing = ", ".join(unpriced_models) or "missing token fields"
                results.append(
                    RuleResult(
                        rule=f"gate: max_cost_increase_pct <= {gates.max_cost_increase_pct:g}%",
                        passed=False,
                        detail=(
                            f"candidate cost ${cand_cost:.4f} is incomplete "
                            f"(unpriced: {missing})"
                        ),
                    )
                )
            else:
                results.append(
                    RuleResult(
                        rule=f"gate: max_cost_increase_pct <= {gates.max_cost_increase_pct:g}%",
                        passed=True,
                        detail=(
                            f"actual cost delta {cost_delta_pct:+.1f}% "
                            f"(${base_cost:.4f} -> ${cand_cost:.4f})"
                        ),
                    )
                )

    if gates.max_cost_per_case_usd is not None:
        priced_cases = [c for c in candidate_cases if c.cost_usd is not None]
        exceeding = [
            c
            for c in priced_cases
            if c.cost_usd is not None and c.cost_usd > gates.max_cost_per_case_usd
        ]
        if exceeding:
            worst = max(exceeding, key=lambda c: c.cost_usd or 0.0)
            results.append(
                RuleResult(
                    rule=f"gate: max_cost_per_case_usd <= ${gates.max_cost_per_case_usd:.4f}",
                    passed=False,
                    detail=(
                        f"{len(exceeding)} case(s) exceeded limit "
                        f"(worst: {worst.case_id} at ${worst.cost_usd:.4f})"
                    ),
                )
            )
        elif not priced_cases or not cand_cost_complete:
            missing = ", ".join(unpriced_models) or "pricing not configured"
            results.append(
                RuleResult(
                    rule=f"gate: max_cost_per_case_usd <= ${gates.max_cost_per_case_usd:.4f}",
                    passed=False,
                    detail=f"candidate per-case cost is incomplete ({missing})",
                )
            )
        else:
            worst = max(priced_cases, key=lambda c: c.cost_usd or 0.0)
            results.append(
                RuleResult(
                    rule=f"gate: max_cost_per_case_usd <= ${gates.max_cost_per_case_usd:.4f}",
                    passed=True,
                    detail=f"max case cost ${worst.cost_usd:.4f} ({worst.case_id})",
                )
            )

    if gates.min_cache_hit_rate is not None:
        target_pct = gates.min_cache_hit_rate * 100.0
        if cand_cache_rate is None:
            results.append(
                RuleResult(
                    rule=f"gate: min_cache_hit_rate >= {target_pct:.1f}%",
                    passed=False,
                    detail="no input tokens recorded to compute cache hit rate",
                )
            )
        else:
            actual_pct = cand_cache_rate * 100.0
            passed = cand_cache_rate >= gates.min_cache_hit_rate
            results.append(
                RuleResult(
                    rule=f"gate: min_cache_hit_rate >= {target_pct:.1f}%",
                    passed=passed,
                    detail=f"actual cache hit rate {actual_pct:.1f}%",
                )
            )

    if gates.max_p95_latency_increase_pct is not None:
        p95_delta = (
            _pct_change(base_p95, cand_p95)
            if (base_p95 is not None and cand_p95 is not None)
            else None
        )
        if p95_delta is None:
            results.append(
                RuleResult(
                    rule=(
                        "gate: max_p95_latency_increase_pct "
                        f"<= {gates.max_p95_latency_increase_pct:g}%"
                    ),
                    passed=False,
                    detail="baseline P95 latency is unavailable or zero",
                )
            )
        else:
            passed = p95_delta <= gates.max_p95_latency_increase_pct
            results.append(
                RuleResult(
                    rule=(
                        "gate: max_p95_latency_increase_pct "
                        f"<= {gates.max_p95_latency_increase_pct:g}%"
                    ),
                    passed=passed,
                    detail=(
                        f"actual P95 delta {p95_delta:+.1f}% "
                        f"({base_p95:.2f}s -> {cand_p95:.2f}s)"
                    ),
                )
            )

    return results


def _last_output(case: CaseResult) -> str:
    return case.turns[-1].assistant_message if case.turns else ""


def _pct_change(before: float, after: float) -> float | None:
    if before <= 0:
        return None
    return round(((after - before) / before) * 100.0, 1)
