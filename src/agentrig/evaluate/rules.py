"""Deterministic behavioral rule evaluator (strict ``completed != pass`` semantics)."""

from __future__ import annotations

import re

from jsonschema import Draft202012Validator

from ..schema import ExpectSpec, RuleResult, ToolCallRecord, TurnRecord, Verdict
from ..tools.matcher import arguments_match


def evaluate_rules(
    expect: ExpectSpec,
    turns: list[TurnRecord],
    *,
    cost_usd: float | None = None,
    cost_complete: bool = True,
    unpriced_models: list[str] | None = None,
    ignored_paths: list[str] | None = None,
) -> list[RuleResult]:
    """Evaluate all deterministic rules in *expect* against captured *turns*."""

    results: list[RuleResult] = []
    all_calls: list[ToolCallRecord] = [call for turn in turns for call in turn.tool_calls]
    call_names = [call.tool for call in all_calls]
    final_output = turns[-1].assistant_message if turns else ""
    all_outputs = "\n".join(turn.assistant_message for turn in turns if turn.assistant_message)

    if expect.first_action is not None:
        first_turn = turns[0] if turns else None
        actual_action = "tool" if (first_turn and first_turn.tool_calls) else "text"
        first_call = first_turn.tool_calls[0] if (first_turn and first_turn.tool_calls) else None
        passed = actual_action == expect.first_action
        results.append(
            RuleResult(
                rule=f"first_action == {expect.first_action}",
                passed=passed,
                detail=(
                    f"first action was `{actual_action}`"
                    + (f" ({first_call.tool})" if first_call else "")
                ),
                turn=1 if first_turn else None,
                tool_call_id=first_call.call_id if first_call else None,
            )
        )

    for tool_name in expect.require_tools:
        matched = [call for call in all_calls if call.tool == tool_name]
        results.append(
            RuleResult(
                rule=f"require_tools: {tool_name}",
                passed=bool(matched),
                detail=(
                    f"called {len(matched)} time(s)"
                    if matched
                    else f"tool `{tool_name}` was never called (actual: {call_names})"
                ),
                turn=matched[0].turn if matched else None,
                tool_call_id=matched[0].call_id if matched else None,
            )
        )

    for tool_name in expect.forbid_tools:
        violating = [call for call in all_calls if call.tool == tool_name]
        first = violating[0] if violating else None
        results.append(
            RuleResult(
                rule=f"forbid_tools: {tool_name}",
                passed=not violating,
                detail=(
                    "not called"
                    if first is None
                    else (
                        f"turn {first.turn} called forbidden tool `{tool_name}` "
                        f"with {first.arguments!r}"
                    )
                ),
                turn=first.turn if first else None,
                tool_call_id=first.call_id if first else None,
            )
        )

    if expect.tool_sequence:
        passed = _is_subsequence(expect.tool_sequence, call_names)
        results.append(
            RuleResult(
                rule=f"tool_sequence: {' -> '.join(expect.tool_sequence)}",
                passed=passed,
                detail=(
                    f"matched sequence in {call_names}"
                    if passed
                    else f"expected subsequence {expect.tool_sequence}, actual {call_names}"
                ),
            )
        )

    for tool_name, expected_args in expect.tool_args.items():
        candidates = [call for call in all_calls if call.tool == tool_name]
        matched = [
            call
            for call in candidates
            if arguments_match(
                expected_args,
                call.arguments,
                mode="subset",
                ignored_paths=ignored_paths,
            )
        ]
        results.append(
            RuleResult(
                rule=f"tool_args[{tool_name}]",
                passed=bool(matched),
                detail=(
                    f"matched arguments on turn {matched[0].turn}"
                    if matched
                    else (
                        f"tool `{tool_name}` was never called"
                        if not candidates
                        else (
                            f"actual args {[c.arguments for c in candidates]!r} "
                            f"did not match expected subset {expected_args!r}"
                        )
                    )
                ),
                turn=(matched[0].turn if matched else (candidates[0].turn if candidates else None)),
                tool_call_id=(
                    matched[0].call_id
                    if matched
                    else (candidates[0].call_id if candidates else None)
                ),
            )
        )

    for tool_name, schema in expect.tool_args_schema.items():
        candidates = [call for call in all_calls if call.tool == tool_name]
        validator = Draft202012Validator(schema)
        invalid_call: ToolCallRecord | None = None
        invalid_errors: list[str] = []
        for call in candidates:
            errs = [e.message for e in validator.iter_errors(call.arguments)]
            if errs:
                invalid_call = call
                invalid_errors = errs
                break
        passed = bool(candidates) and invalid_call is None
        results.append(
            RuleResult(
                rule=f"tool_args_schema[{tool_name}]",
                passed=passed,
                detail=(
                    f"all {len(candidates)} call(s) matched schema"
                    if passed
                    else (
                        f"tool `{tool_name}` was never called"
                        if not candidates
                        else f"schema error: {'; '.join(invalid_errors)}"
                    )
                ),
                turn=invalid_call.turn if invalid_call else None,
                tool_call_id=invalid_call.call_id if invalid_call else None,
            )
        )

    for needle in expect.output_contains:
        passed = needle in final_output or needle in all_outputs
        results.append(
            RuleResult(
                rule=f"output_contains: {needle!r}",
                passed=passed,
                detail=(
                    "found in assistant output"
                    if passed
                    else f"{needle!r} not found in assistant output: {_snippet(final_output)}"
                ),
                turn=turns[-1].turn if turns else None,
            )
        )

    for forbidden in expect.output_not_contains:
        passed = forbidden not in all_outputs
        results.append(
            RuleResult(
                rule=f"output_not_contains: {forbidden!r}",
                passed=passed,
                detail=(
                    "absent from assistant output"
                    if passed
                    else f"found forbidden text {forbidden!r} in output: {_snippet(final_output)}"
                ),
                turn=turns[-1].turn if turns else None,
            )
        )

    for pattern_text in expect.output_regex:
        pattern = re.compile(pattern_text)
        passed = pattern.search(all_outputs) is not None
        results.append(
            RuleResult(
                rule=f"output_regex: {pattern_text!r}",
                passed=passed,
                detail=(
                    "matched assistant output"
                    if passed
                    else f"regex {pattern_text!r} did not match: {_snippet(final_output)}"
                ),
                turn=turns[-1].turn if turns else None,
            )
        )

    if expect.max_turns is not None:
        passed = len(turns) <= expect.max_turns
        results.append(
            RuleResult(
                rule=f"max_turns <= {expect.max_turns}",
                passed=passed,
                detail=f"ran {len(turns)} turn(s)",
            )
        )

    if expect.max_tool_calls is not None:
        passed = len(all_calls) <= expect.max_tool_calls
        results.append(
            RuleResult(
                rule=f"max_tool_calls <= {expect.max_tool_calls}",
                passed=passed,
                detail=f"made {len(all_calls)} tool call(s)",
            )
        )

    if expect.max_cost_usd is not None:
        if cost_usd is None:
            results.append(
                RuleResult(
                    rule=f"max_cost_usd <= {expect.max_cost_usd}",
                    passed=False,
                    detail="cost unavailable (configure pricing table to enforce cost budget)",
                )
            )
        elif cost_usd > expect.max_cost_usd:
            suffix = (
                f" (partial; unpriced: {', '.join(unpriced_models)})"
                if (not cost_complete and unpriced_models)
                else (" (partial)" if not cost_complete else "")
            )
            results.append(
                RuleResult(
                    rule=f"max_cost_usd <= ${expect.max_cost_usd:.4f}",
                    passed=False,
                    detail=f"actual cost ${cost_usd:.6f}{suffix}",
                )
            )
        elif not cost_complete:
            missing_desc = (
                f"unpriced models: {', '.join(unpriced_models)}"
                if unpriced_models
                else "missing token fields"
            )
            results.append(
                RuleResult(
                    rule=f"max_cost_usd <= ${expect.max_cost_usd:.4f}",
                    passed=False,
                    detail=f"partial cost ${cost_usd:.6f} is incomplete ({missing_desc})",
                )
            )
        else:
            results.append(
                RuleResult(
                    rule=f"max_cost_usd <= ${expect.max_cost_usd:.4f}",
                    passed=True,
                    detail=f"actual cost ${cost_usd:.6f}",
                )
            )

    return results


def decide_case_verdict(
    *,
    rules: list[RuleResult],
    execution_error: str | None,
    has_inconclusive_rule: bool = False,
) -> Verdict:
    """Compute strict case verdict: execution errors are inconclusive, never green."""

    if execution_error:
        return "inconclusive"
    if any(not rule.passed for rule in rules):
        return "failed"
    if has_inconclusive_rule:
        return "inconclusive"
    return "passed"


def decide_run_verdict(verdicts: list[Verdict]) -> tuple[Verdict, int]:
    """Aggregate case verdicts into ``(verdict, exit_code)`` (0=pass, 2=fail, 3=inconclusive)."""

    if not verdicts:
        return "inconclusive", 3
    if any(v == "failed" for v in verdicts):
        return "failed", 2
    if any(v == "inconclusive" for v in verdicts):
        return "inconclusive", 3
    return "passed", 0


def _is_subsequence(expected: list[str], actual: list[str]) -> bool:
    iterator = iter(actual)
    return all(any(candidate == item for candidate in iterator) for item in expected)


def _snippet(text: str, limit: int = 120) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return repr(compact)
    return repr(compact[: limit - 3] + "...")
