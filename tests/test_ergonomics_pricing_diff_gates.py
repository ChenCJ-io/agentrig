"""Tests for filtering/rerun, partial pricing, failure diagnostics, retry/warmup/repeat, diff gates, and Agno multimodal preservation."""

from __future__ import annotations

import base64
import json
import sys
import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from agentrig.cli import main
from agentrig.config import load_cases
from agentrig.evaluate import compare_runs, evaluate_rules
from agentrig.pricing import attribute_cost_usd
from agentrig.report import (
    render_diff_console,
    render_diff_html,
    render_diff_markdown,
    render_junit_xml,
    render_run_console,
    render_run_html,
    render_run_markdown,
)
from agentrig.report.diagnostics import extract_error_tool_contexts
from agentrig.schema import (
    CaseResult,
    DiffGates,
    ExpectSpec,
    ModelRate,
    ProjectConfig,
    RunReport,
    TargetConfig,
    ToolCallRecord,
    TurnRecord,
)
from agentrig.sdk.adapters.agno import _is_agno_tool_result, _serialize_agno_result
from agentrig.tools.simulator import OpenAICompatibleModelClient

# 1x1 transparent PNG bytes
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def _write_yaml(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_load_cases_supports_tags_exclude_tags_regex_and_comma_filter(tmp_path: Path) -> None:
    cfg = ProjectConfig(target=TargetConfig(name="demo", entry="agent:app"))
    _write_yaml(
        tmp_path / ".agentrig/cases/06_canvas_revise.yaml",
        "id: 06_canvas_revise\nname: Canvas revise\ntags: [p0, rework, canvas]\ninput: hi\n",
    )
    _write_yaml(
        tmp_path / ".agentrig/cases/13_revise_incremental.yaml",
        "id: 13_revise_incremental\nname: Incremental revise\ntags: [p0, rework]\ninput: hi\n",
    )
    _write_yaml(
        tmp_path / ".agentrig/cases/40_multistage_slow.yaml",
        "id: 40_multistage_slow\nname: Multistage slow\ntags: [p1, multistage, slow]\ninput: hi\n",
    )

    # Regex alternation (exact pattern that previously failed!)
    by_regex = load_cases(tmp_path, cfg, case_filter="06_canvas|13_revise")
    assert [c.case_id for c in by_regex] == ["06_canvas_revise", "13_revise_incremental"]

    # Comma-separated multi-select
    by_comma = load_cases(tmp_path, cfg, case_filter="06_canvas,40_multistage")
    assert [c.case_id for c in by_comma] == ["06_canvas_revise", "40_multistage_slow"]

    # Quantifier regex with comma inside {m,n} must not be split on comma
    by_quant = load_cases(tmp_path, cfg, case_filter=r"^(06|13)_[a-z]{3,10}")
    assert [c.case_id for c in by_quant] == ["06_canvas_revise", "13_revise_incremental"]

    # Invalid regex safely falls back to literal substring without raising
    assert load_cases(tmp_path, cfg, case_filter="[unclosed") == []

    # Tag & exclude-tag filtering
    by_tag = load_cases(tmp_path, cfg, tags=["p0"])
    assert [c.case_id for c in by_tag] == ["06_canvas_revise", "13_revise_incremental"]

    by_multi_tag_excl = load_cases(tmp_path, cfg, tags=["rework,multistage"], exclude_tags=["slow"])
    assert [c.case_id for c in by_multi_tag_excl] == [
        "06_canvas_revise",
        "13_revise_incremental",
    ]


def test_partial_multimodel_pricing_and_glob_rates() -> None:
    rates = {
        "qwen4-max": ModelRate(
            input_per_million=Decimal("1.60"),
            output_per_million=Decimal("6.40"),
            cached_input_per_million=Decimal("0.32"),
        ),
        "qwen3.8-*": ModelRate(
            input_per_million=Decimal("0.50"),
            output_per_million=Decimal("2.00"),
        ),
        "*": ModelRate(
            input_per_million=Decimal("10.00"),
            output_per_million=Decimal("20.00"),
        ),
    }

    # Exact match beats glob; specific glob beats wildcard '*'
    usages = [
        {
            "model": "qwen4-max",
            "input_tokens": 1_000_000,
            "cached_input_tokens": 500_000,
            "output_tokens": 100_000,
        },
        {
            "model": "qwen3.8-flash",
            "input_tokens": 1_000_000,
            "output_tokens": 100_000,
        },
    ]
    full = attribute_cost_usd(usages, rates)
    # qwen4-max: 0.5*1.6 + 0.5*0.32 + 0.1*6.4 = 0.8 + 0.16 + 0.64 = 1.60
    # qwen3.8-flash (via qwen3.8-*): 1.0*0.5 + 0.1*2.0 = 0.70
    assert full.complete is True
    assert full.unpriced_models == []
    assert full.cost_usd == pytest.approx(2.30)

    # Without glob fallback, unpriced sub-model does NOT wipe out priced primary model cost
    rates_no_glob = {"qwen4-max": rates["qwen4-max"]}
    partial = attribute_cost_usd(usages, rates_no_glob)
    assert partial.complete is False
    assert partial.unpriced_models == ["qwen3.8-flash"]
    assert partial.cost_usd == pytest.approx(1.60)

    # max_cost_usd fails strictly when cost is incomplete even if partial cost is below budget
    rules_incomplete = evaluate_rules(
        ExpectSpec(max_cost_usd=5.0),
        [],
        cost_usd=partial.cost_usd,
        cost_complete=partial.complete,
        unpriced_models=partial.unpriced_models,
    )
    assert len(rules_incomplete) == 1
    assert not rules_incomplete[0].passed
    assert "qwen3.8-flash" in rules_incomplete[0].detail

    # Over-budget partial cost fails immediately with actual cost
    rules_over = evaluate_rules(
        ExpectSpec(max_cost_usd=1.0),
        [],
        cost_usd=partial.cost_usd,
        cost_complete=partial.complete,
        unpriced_models=partial.unpriced_models,
    )
    assert not rules_over[0].passed
    assert "$1.600000" in rules_over[0].detail


def test_failure_tool_error_context_and_attachment_thumbnails(tmp_path: Path) -> None:
    img_path = tmp_path / "sample.png"
    img_path.write_bytes(_TINY_PNG)

    turns = [
        TurnRecord(
            turn=1,
            user_message="修改这张成品图",
            attachments=[str(img_path)],
            assistant_message="我重新建单了",
            tool_calls=[
                ToolCallRecord(
                    call_id="c1",
                    turn=1,
                    seq=1,
                    tool="revise_retouch_task",
                    arguments={"task_id": "t1"},
                    result={
                        "content": {
                            "ok": False,
                            "code": "invalid_edit_asset",
                            "error": "待修改的图片不属于该任务的成品",
                        },
                        "image_count": 0,
                    },
                    source="observed",
                    risk="write",
                ),
                ToolCallRecord(
                    call_id="c2",
                    turn=1,
                    seq=2,
                    tool="create_retouch_task",
                    arguments={"recipe_id": "r1"},
                    result={"ok": True},
                    source="observed",
                    risk="write",
                ),
            ],
        )
    ]
    rules = evaluate_rules(ExpectSpec(forbid_tools=["create_retouch_task"]), turns)
    case = CaseResult(
        case_id="06_canvas_revise",
        name="Canvas revise",
        tags=["p0", "rework"],
        verdict="failed",
        turns=turns,
        rules=rules,
        input_tokens=10000,
        output_tokens=200,
        cached_input_tokens=8000,
        cost_usd=0.005,
        cost_complete=False,
        unpriced_models=["qwen3.8-flash"],
        duration_seconds=3.2,
        sources_summary={"observed": 2},
    )

    contexts = extract_error_tool_contexts(case)
    assert len(contexts) == 1
    assert contexts[0].tool == "revise_retouch_task"
    assert "invalid_edit_asset" in contexts[0].summary

    report = RunReport(
        run_id="run_diag",
        target="guangli",
        verdict="failed",
        exit_code=2,
        cases=[case],
        total_input_tokens=10000,
        total_output_tokens=200,
        total_cached_input_tokens=8000,
        total_cost_usd=0.005,
        cost_complete=False,
        unpriced_models=["qwen3.8-flash"],
        elapsed_seconds=3.2,
    )

    console = render_run_console(report)
    assert "Tool error context (Turn 1, revise_retouch_task)" in console
    assert "invalid_edit_asset" in console
    assert "unpriced models: qwen3.8-flash" in console
    assert "Cache: 80.0%" in console
    assert "Tags:" in console and "p0 0/1" in console

    md = render_run_markdown(report)
    assert "invalid_edit_asset" in md
    assert "Pass Rate by Tag" in md
    assert "qwen3.8-flash" in md

    html_out = render_run_html(report)
    assert "call-error" in html_out
    assert "invalid_edit_asset" in html_out
    assert "data:image/png;base64," in html_out
    assert "qwen3.8-flash" in html_out

    junit_xml = render_junit_xml(report)
    ET.fromstring(junit_xml)
    assert "invalid_edit_asset" in junit_xml


def test_diff_apples_to_apples_metrics_and_ci_gates() -> None:
    base_cases = [
        CaseResult(
            case_id="c1",
            name="Case 1",
            tags=["p0"],
            verdict="passed",
            input_tokens=1000,
            output_tokens=100,
            cached_input_tokens=800,
            cost_usd=0.010,
            duration_seconds=2.0,
        ),
        CaseResult(
            case_id="c2",
            name="Case 2",
            tags=["p0", "rework"],
            verdict="passed",
            input_tokens=1000,
            output_tokens=100,
            cached_input_tokens=800,
            cost_usd=0.010,
            duration_seconds=4.0,
        ),
    ]
    # Candidate adds a huge new case c3, while c1/c2 only grew tokens by +20% and cost by +20%.
    cand_cases = [
        CaseResult(
            case_id="c1",
            name="Case 1",
            tags=["p0"],
            verdict="passed",
            input_tokens=1200,
            output_tokens=120,
            cached_input_tokens=600,  # 50% cache hit
            cost_usd=0.012,
            duration_seconds=2.5,
        ),
        CaseResult(
            case_id="c2",
            name="Case 2",
            tags=["p0", "rework"],
            verdict="passed",
            input_tokens=1200,
            output_tokens=120,
            cached_input_tokens=600,  # 50% cache hit
            cost_usd=0.012,
            duration_seconds=6.0,
        ),
        CaseResult(
            case_id="c3_new",
            name="Added Case",
            tags=["p1"],
            verdict="passed",
            input_tokens=99000,
            output_tokens=1000,
            cached_input_tokens=0,
            cost_usd=0.500,
            duration_seconds=50.0,
        ),
    ]
    baseline = RunReport(
        run_id="base",
        target="demo",
        verdict="passed",
        exit_code=0,
        cases=base_cases,
        total_input_tokens=2000,
        total_output_tokens=200,
        total_cached_input_tokens=1600,
        total_cost_usd=0.020,
        elapsed_seconds=5.0,
    )
    candidate = RunReport(
        run_id="cand",
        target="demo",
        verdict="passed",
        exit_code=0,
        cases=cand_cases,
        total_input_tokens=101400,
        total_output_tokens=1240,
        total_cached_input_tokens=1200,
        total_cost_usd=0.524,
        elapsed_seconds=55.0,
    )

    # Without gates: overlapping scope is strictly c1 + c2 (NOT distorted by c3_new!)
    diff_open = compare_runs(baseline, candidate)
    assert diff_open.verdict == "passed"
    assert diff_open.exit_code == 0
    assert diff_open.compared_cases == 2
    assert diff_open.token_delta_pct == pytest.approx(20.0)
    assert diff_open.baseline_cost_usd == pytest.approx(0.020)
    assert diff_open.candidate_cost_usd == pytest.approx(0.024)
    assert diff_open.baseline_cache_hit_rate == pytest.approx(0.8)
    assert diff_open.candidate_cache_hit_rate == pytest.approx(0.5)

    # With strict CI gates: functional tests passed, but efficiency regressions fail exit code 2!
    gates = DiffGates(
        max_token_increase_pct=10.0,
        max_cost_increase_pct=15.0,
        max_cost_per_case_usd=0.011,
        min_cache_hit_rate=0.70,
        max_p95_latency_increase_pct=20.0,
    )
    diff_gated = compare_runs(baseline, candidate, gates=gates)
    assert diff_gated.verdict == "failed"
    assert diff_gated.exit_code == 2
    assert len(diff_gated.failed_gates) == 5

    md = render_diff_markdown(diff_gated)
    assert "Efficiency & Cost Summary" in md
    assert "KV Cache Hit" in md
    assert "Latency P95" in md
    assert "CI Regression Gates" in md
    assert "Pass Rate by Tag" in md

    console = render_diff_console(diff_gated)
    assert "CI GATES" in console
    assert "Cache: 80.0% -> 50.0%" in console
    assert "P95:" in console

    html_diff = render_diff_html(diff_gated)
    assert "CI Regression Gates" in html_diff
    assert "KV Cache Hit" in html_diff


async def test_openai_model_client_retries_429_and_503() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, text="rate limited")
        if calls == 2:
            return httpx.Response(503, text="upstream unavailable")
        return httpx.Response(
            200,
            json={
                "model": "judge-mini",
                "choices": [{"message": {"content": '{"passed": true, "reason": "ok"}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    client = OpenAICompatibleModelClient(
        transport=httpx.MockTransport(handler),
        max_retries=2,
        base_backoff=0.0,
    )
    out = await client.generate_json(
        messages=[{"role": "user", "content": "hi"}],
        json_schema={"type": "object", "properties": {"passed": {"type": "boolean"}}},
        base_url="https://mock.local/v1",
        model="judge-mini",
        api_key="test-key",
        timeout=5.0,
        options={},
    )
    assert calls == 3
    assert out.value == {"passed": True, "reason": "ok"}
    assert out.metadata["retries"] == 2


def test_cli_rerun_failed_warmup_repeat_flaky_retry_and_partial_cost(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agentrig.runner._RETRY_BASE_DELAY_SECONDS", 0.0)
    work = tmp_path / "proj"
    work.mkdir()
    state_file = work / "counter.json"
    state_file.write_text("{}", encoding="utf-8")

    # Local deterministic target exercising:
    # - multi-model usage (primary priced + sub-model unpriced)
    # - flaky case (fails first attempt, passes subsequent attempts)
    # - transient error case (raises on first call, succeeds on retry)
    # - warmup order tracking
    (work / "agent.py").write_text(
        f"""from __future__ import annotations
import json
from pathlib import Path
from agentrig.sdk import current

STATE = Path({str(state_file)!r})

def _bump(key: str) -> int:
    data = json.loads(STATE.read_text(encoding="utf-8"))
    data[key] = int(data.get(key, 0)) + 1
    if key.startswith("order:"):
        order = list(data.get("order", []))
        order.append(key.split(":", 1)[1])
        data["order"] = order
    STATE.write_text(json.dumps(data), encoding="utf-8")
    return data[key]

def app(messages, ctx=None):
    prompt = messages[-1]["content"]
    _bump(f"order:{{prompt}}")
    if prompt == "flaky":
        n = _bump("flaky")
        return {{
            "content": "BAD" if n == 1 else "GOOD",
            "usage": [{{"model": "m-main", "input_tokens": 1000, "cached_input_tokens": 500, "output_tokens": 100}}],
        }}
    if prompt == "transient":
        n = _bump("transient")
        if n == 1:
            raise RuntimeError("transient upstream 503")
        return {{
            "content": "OK",
            "usage": [{{"model": "m-main", "input_tokens": 1000, "cached_input_tokens": 500, "output_tokens": 100}}],
        }}
    if prompt == "multimodel":
        return {{
            "content": "OK",
            "usage": [
                {{"model": "m-main", "input_tokens": 1000, "cached_input_tokens": 500, "output_tokens": 100}},
                {{"model": "m-unpriced-sub", "input_tokens": 200, "output_tokens": 50}},
            ],
        }}
    return {{
        "content": "OK",
        "usage": [{{"model": "m-main", "input_tokens": 1000, "cached_input_tokens": 500, "output_tokens": 100}}],
    }}
""",
        encoding="utf-8",
    )
    _write_yaml(
        work / "agentrig.yaml",
        f"""version: 1
target:
  name: demo-agent
  entry: agent.py:app
  adapter: callable
  python: "{sys.executable}"
  cwd: .
pricing:
  m-main:
    input_per_million: 2.0
    output_per_million: 4.0
    cached_input_per_million: 0.5
concurrency: 2
""",
    )
    _write_yaml(
        work / ".agentrig/cases/01_multi.yaml",
        'id: 01_multi\nname: Multi model\ntags: [p0, cost]\ninput: "multimodel"\nexpect:\n  output_contains: ["OK"]\n',
    )
    _write_yaml(
        work / ".agentrig/cases/02_flaky.yaml",
        'id: 02_flaky\nname: Flaky case\ntags: [p0, stability]\ninput: "flaky"\nexpect:\n  output_contains: ["GOOD"]\n',
    )
    _write_yaml(
        work / ".agentrig/cases/03_transient.yaml",
        'id: 03_transient\nname: Transient error\ntags: [p1, retry]\ninput: "transient"\nexpect:\n  output_contains: ["OK"]\n',
    )

    # 1. Run with --warmup and --retry-inconclusive 1:
    #    - 01_multi passes with partial cost (not wiping out total_cost_usd!)
    #    - 02_flaky fails on attempt 1
    #    - 03_transient fails once then passes on retry (retried=True, retry_count=1)
    rc1 = main(
        [
            "test",
            "--config",
            str(work / "agentrig.yaml"),
            "--warmup",
            "--retry-inconclusive",
            "1",
            "--format",
            "json",
        ]
    )
    assert rc1 == 2
    rep1 = json.loads(capsys.readouterr().out)
    assert rep1["total_cost_usd"] is not None and rep1["total_cost_usd"] > 0
    assert rep1["cost_complete"] is False
    assert rep1["unpriced_models"] == ["m-unpriced-sub"]

    by_id = {c["case_id"]: c for c in rep1["cases"]}
    assert by_id["01_multi"]["verdict"] == "passed"
    assert by_id["01_multi"]["tags"] == ["p0", "cost"]
    assert by_id["01_multi"]["unpriced_models"] == ["m-unpriced-sub"]
    assert by_id["02_flaky"]["verdict"] == "failed"
    assert by_id["03_transient"]["verdict"] == "passed"
    assert by_id["03_transient"]["retried"] is True
    assert by_id["03_transient"]["retry_count"] == 1

    # Confirm warmup ran 01_multi ("multimodel") first
    order = json.loads(state_file.read_text(encoding="utf-8"))["order"]
    assert order[0] == "multimodel"

    # 2. --rerun-failed (defaults to `last`) only runs 02_flaky, which now passes!
    rc2 = main(
        [
            "test",
            "--config",
            str(work / "agentrig.yaml"),
            "--rerun-failed",
            "--format",
            "json",
        ]
    )
    assert rc2 == 0
    rep2 = json.loads(capsys.readouterr().out)
    assert [c["case_id"] for c in rep2["cases"]] == ["02_flaky"]
    assert rep2["cases"][0]["verdict"] == "passed"

    # 3. Calling --rerun-failed again when last run passed cleanly returns 0 with empty cases
    rc3 = main(
        [
            "test",
            "--config",
            str(work / "agentrig.yaml"),
            "--rerun-failed",
            "--format",
            "json",
        ]
    )
    assert rc3 == 0
    rep3 = json.loads(capsys.readouterr().out)
    assert rep3["cases"] == []

    # 4. Reset counter and verify --repeat 3 detects flaky (passed_attempts=2/3, flaky=True)
    state_file.write_text("{}", encoding="utf-8")
    rc4 = main(
        [
            "test",
            "--config",
            str(work / "agentrig.yaml"),
            "--tag",
            "stability",
            "--repeat",
            "3",
            "--format",
            "json",
        ]
    )
    assert rc4 == 2
    rep4 = json.loads(capsys.readouterr().out)
    assert len(rep4["cases"]) == 1
    flaky_case = rep4["cases"][0]
    assert flaky_case["attempts"] == 3
    assert flaky_case["passed_attempts"] == 2
    assert flaky_case["flaky"] is True


def test_agno_adapter_preserves_tool_result_multimodal_payload() -> None:
    class ToolResult:
        __module__ = "agno.tools.function"

        def __init__(self, content: str, images: list[Any]) -> None:
            self.content = content
            self.images = images

    tr = ToolResult('{"ok": true, "asset": "a1"}', images=[object(), object()])
    assert _is_agno_tool_result(tr) is True
    assert _serialize_agno_result(tr) == {
        "content": {"ok": True, "asset": "a1"},
        "image_count": 2,
    }
    assert _is_agno_tool_result({"ok": True}) is False
