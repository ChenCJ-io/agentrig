"""Behavioral rule evaluation, optional rubric judging, and A/B regression diff."""

from __future__ import annotations

from .diff import align_tool_calls, compare_runs
from .judge import evaluate_rubric
from .rules import decide_case_verdict, decide_run_verdict, evaluate_rules

__all__ = [
    "align_tool_calls",
    "compare_runs",
    "decide_case_verdict",
    "decide_run_verdict",
    "evaluate_rubric",
    "evaluate_rules",
]
