"""Unit tests for rule evaluation, rubric judge, A/B diff, and offline HTML/Markdown/JUnit reports."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

import pytest

from agentrig.evaluate import (
    align_tool_calls,
    compare_runs,
    decide_case_verdict,
    decide_run_verdict,
    evaluate_rubric,
    evaluate_rules,
)
from agentrig.report import (
    render_diff_console,
    render_diff_html,
    render_diff_markdown,
    render_junit_xml,
    render_run_console,
    render_run_html,
    render_run_markdown,
)
from agentrig.schema import (
    CaseResult,
    ExpectSpec,
    ModelConfig,
    RunReport,
    ToolCallRecord,
    TurnRecord,
)
from agentrig.tools.simulator import ModelOutput


def _sample_turns() -> list[TurnRecord]:
    return [
        TurnRecord(
            turn=1,
            user_message="Refund ORD-1",
            assistant_message="Found ORD-1 ($99). Please confirm.",
            tool_calls=[
                ToolCallRecord(
                    call_id="c1",
                    turn=1,
                    seq=1,
                    tool="lookup_order",
                    arguments={"order_id": "ORD-1"},
                    result={"status": "paid", "amount": 99},
                    source="replay",
                    risk="read",
                )
            ],
        )
    ]


def test_evaluate_rules_and_strict_verdicts() -> None:
    turns = _sample_turns()
    passing = evaluate_rules(
        ExpectSpec(
            first_action="tool",
            require_tools=["lookup_order"],
            forbid_tools=["delete_order"],
            tool_sequence=["lookup_order"],
            tool_args={"lookup_order": {"order_id": "ORD-1"}},
            tool_args_schema={
                "lookup_order": {
                    "type": "object",
                    "properties": {"order_id": {"type": "string"}},
                    "required": ["order_id"],
                }
            },
            output_contains=["confirm"],
            output_not_contains=["deleted"],
            output_regex=[r"ORD-\d+"],
            max_turns=2,
            max_tool_calls=2,
            max_cost_usd=0.05,
        ),
        turns,
        cost_usd=0.002,
    )
    assert all(r.passed for r in passing)
    assert decide_case_verdict(rules=passing, execution_error=None) == "passed"

    # Execution error always yields inconclusive, never passed.
    assert decide_case_verdict(rules=passing, execution_error="timeout") == "inconclusive"

    failing = evaluate_rules(
        ExpectSpec(forbid_tools=["lookup_order"], output_contains=["missing"]),
        turns,
    )
    assert decide_case_verdict(rules=failing, execution_error=None) == "failed"
    assert decide_run_verdict(["passed", "failed"]) == ("failed", 2)
    assert decide_run_verdict(["passed", "inconclusive"]) == ("inconclusive", 3)
    assert decide_run_verdict(["passed", "passed"]) == ("passed", 0)


async def test_evaluate_rubric_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_JUDGE_KEY", "k")

    class _FakeJudgeClient:
        async def generate_json(self, **kwargs: Any) -> ModelOutput:
            return ModelOutput(
                value={"passed": True, "reason": "Asked user to confirm before refunding."},
                raw_text="{}",
            )

    res = await evaluate_rubric(
        "Agent asks confirmation before refunding",
        _sample_turns(),
        ModelConfig(model="fake-judge", api_key_env="FAKE_JUDGE_KEY"),
        client=_FakeJudgeClient(),
    )
    assert res.passed
    assert "confirm" in res.detail.lower()


def test_compare_runs_alignment_and_reports_including_xss_escape() -> None:
    base_case = CaseResult(
        case_id="refund_order",
        name="Refund confirm <script>alert(1)</script>",
        verdict="passed",
        turns=_sample_turns(),
        input_tokens=100,
        output_tokens=30,
        cost_usd=0.001,
        duration_seconds=1.0,
        sources_summary={"replay": 1},
    )
    cand_turns = [
        TurnRecord(
            turn=1,
            user_message="Refund ORD-1",
            assistant_message="Refunded immediately!",
            tool_calls=[
                ToolCallRecord(
                    call_id="c1",
                    turn=1,
                    seq=1,
                    tool="lookup_order",
                    arguments={"order_id": "ORD-1"},
                    result={"status": "paid"},
                    source="replay",
                ),
                ToolCallRecord(
                    call_id="c2",
                    turn=1,
                    seq=2,
                    tool="create_refund",
                    arguments={"order_id": "ORD-1"},
                    result={"refund_id": "RF-1"},
                    source="simulated",
                    risk="write",
                ),
            ],
        )
    ]
    cand_rules = evaluate_rules(ExpectSpec(forbid_tools=["create_refund"]), cand_turns)
    cand_case = CaseResult(
        case_id="refund_order",
        name="Refund confirm <script>alert(1)</script>",
        verdict="failed",
        turns=cand_turns,
        rules=cand_rules,
        input_tokens=140,
        output_tokens=60,
        cost_usd=0.002,
        duration_seconds=1.5,
        sources_summary={"replay": 1, "simulated": 1},
    )

    baseline = RunReport(
        run_id="run_base",
        target="refund-agent",
        version="v1",
        framework="langgraph",
        verdict="passed",
        exit_code=0,
        cases=[base_case],
        total_input_tokens=100,
        total_output_tokens=30,
        total_cost_usd=0.001,
        elapsed_seconds=1.0,
    )
    candidate = RunReport(
        run_id="run_cand",
        target="refund-agent",
        version="v2",
        framework="langgraph",
        verdict="failed",
        exit_code=2,
        cases=[cand_case],
        total_input_tokens=140,
        total_output_tokens=60,
        total_cost_usd=0.002,
        elapsed_seconds=1.5,
    )

    steps = align_tool_calls(base_case.all_tool_calls, cand_case.all_tool_calls)
    assert [s.status for s in steps] == ["same", "added"]

    diff = compare_runs(baseline, candidate)
    assert diff.verdict == "failed"
    assert diff.exit_code == 2
    assert diff.count("regressed") == 1

    # Console, Markdown, JUnit XML, and Offline HTML all render cleanly and escape HTML.
    assert "Exit code: 2" in render_run_console(candidate)
    assert "REGRESSED" in render_diff_console(diff)
    assert "AgentRig Regression Report" in render_run_markdown(candidate)
    assert "AgentRig A/B Diff Report" in render_diff_markdown(diff)
    ET.fromstring(render_junit_xml(candidate))

    run_html = render_run_html(candidate)
    assert "<script>alert(1)</script>" not in run_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in run_html
    assert "forbid_tools: create_refund" in run_html

    diff_html = render_diff_html(diff)
    assert "<script>alert(1)</script>" not in diff_html
    assert "create_refund" in diff_html
