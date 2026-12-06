"""Tests for passthrough observe(), structured TurnInput/context, and guard glob matching."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import agentrig
from agentrig.config import LoadedCase
from agentrig.report.html import render_run_html
from agentrig.runner import run_suite
from agentrig.schema import (
    CaseSpec,
    ExpectSpec,
    FixtureCall,
    FixtureFile,
    ProjectConfig,
    TargetConfig,
    TurnInput,
)
from agentrig.tools.guard import SideEffectGuard, infer_tool_risk


def test_guard_write_tokens_and_glob_patterns() -> None:
    assert infer_tool_risk("revise_retouch_task") == "write"
    assert infer_tool_risk("continue_retouch_task") == "write"
    assert infer_tool_risk("open_interaction") == "write"
    assert infer_tool_risk("generate_more") == "write"
    assert infer_tool_risk("fde:create_task") == "write"
    assert infer_tool_risk("fde:list_recipes") == "read"

    guard = SideEffectGuard(
        "read_only",
        allow_tools=["fde:get_*", "hub:read_*"],
        deny_tools=["fde:delete_*"],
        tool_risks={
            "fde:*": "write",
            "fde:list_recipes": "read",
            "recommend_references": "write",
        },
    )
    assert guard.risk_of("fde:list_recipes") == "read"
    assert guard.risk_of("fde:custom_action") == "write"
    assert guard.risk_of("recommend_references") == "write"
    assert guard.check_live("fde:list_recipes").allowed is True
    assert guard.check_live("fde:get_recipes").allowed is True
    assert guard.check_live("fde:custom_action").allowed is False
    assert guard.check_live("fde:delete_project").allowed is False


def test_in_process_observe_records_without_polluting_fixtures(tmp_path: Path) -> None:
    @agentrig.tool
    def fde_query(recipe_id: str) -> dict[str, Any]:
        return {"id": recipe_id, "steps": 2}

    save_path = tmp_path / "recorded.yaml"
    with agentrig.record(save_path, guard="read_only") as rig:
        raw = fde_query(recipe_id="rec_1")
        agentrig.observe(
            "create_retouch_task",
            {"recipe_id": "rec_1", "rows": [{"slots": {"model": "ast_1"}}]},
            result={"ok": True, "task_id": "tsk_1"},
            duration_ms=12.5,
        )
        assert raw["id"] == "rec_1"

    assert [c.tool for c in rig.calls] == ["fde_query", "create_retouch_task"]
    assert rig.calls[0].source == "live"
    assert rig.calls[1].source == "observed"
    rig.assert_called("create_retouch_task", args={"recipe_id": "rec_1"})
    # Observed business tools must not pollute VCR fixtures.
    loaded_yaml = save_path.read_text(encoding="utf-8")
    assert "fde_query" in loaded_yaml
    assert "create_retouch_task" not in loaded_yaml


def test_subprocess_structured_turn_input_and_observe(tmp_path: Path) -> None:
    agent_file = tmp_path / "dual_agent.py"
    agent_file.write_text(
        """
from __future__ import annotations
import agentrig

@agentrig.tool
def fde_get_recipe(recipe_id: str) -> dict:
    raise RuntimeError("must be replayed by VCR")

def run(messages: list[dict], context) -> dict:
    recipe_id = str(context.initial_state.get("recipe_id", "rec_default"))
    if context.turn == 1:
        recipe = fde_get_recipe(recipe_id=recipe_id)
        agentrig.observe(
            "create_retouch_task",
            {
                "recipe_id": recipe["id"],
                "attachments": list(context.attachments),
                "mode": context.turn_state.get("mode", "default"),
            },
            result={"ok": True, "task_id": "tsk_001"},
            duration_ms=4.2,
        )
        return {
            "content": f"已收到 {len(context.attachments)} 张图，开始制作",
            "usage": {"input_tokens": 120, "output_tokens": 30, "model": "qwen4-max"},
        }
    return {
        "content": f"第 {context.turn} 轮收到确认：{context.turn_state.get('action')}",
        "usage": {"input_tokens": 80, "output_tokens": 20, "model": "qwen4-max"},
    }
""".lstrip(),
        encoding="utf-8",
    )

    config = ProjectConfig(
        target=TargetConfig(
            name="dual-demo",
            entry=f"{agent_file}:run",
            adapter="callable",
            python=sys.executable,
            cwd=str(tmp_path),
        ),
        tool_mode="replay",
        fallback="error",
        concurrency=1,
    )
    case_spec = CaseSpec(
        id="multimodal_dual_layer",
        name="Dual-layer observe + VCR replay + structured turns",
        initial_state={"recipe_id": "rec_tryon"},
        input=[
            TurnInput(
                text="帮我换衣服",
                attachments=["img_model.png", "img_top.png"],
                state={"mode": "tryon"},
            ),
            TurnInput(
                text="确认继续",
                state={"action": "proceed_as_is"},
            ),
        ],
        expect=ExpectSpec(
            first_action="tool",
            require_tools=["fde_get_recipe", "create_retouch_task"],
            tool_args={
                "create_retouch_task": {
                    "recipe_id": "rec_tryon",
                    "attachments": ["img_model.png", "img_top.png"],
                    "mode": "tryon",
                }
            },
            output_contains=["proceed_as_is"],
            max_turns=2,
        ),
    )
    fixture = FixtureFile(
        version=1,
        calls=[
            FixtureCall(
                tool="fde_get_recipe",
                match={"recipe_id": "rec_tryon"},
                returns={"id": "rec_tryon", "name": "换装标准链"},
            )
        ],
    )
    loaded = LoadedCase(
        case_id="multimodal_dual_layer",
        path=tmp_path / "case.yaml",
        spec=case_spec,
        fixture=fixture,
    )

    report, _ = asyncio.run(run_suite(config, [loaded], project_root=tmp_path, persist_run=False))
    assert report.verdict == "passed", report.cases[0].model_dump()
    assert report.exit_code == 0
    assert report.total_input_tokens == 200
    assert report.total_output_tokens == 50
    case_res = report.cases[0]
    assert [c.source for c in case_res.all_tool_calls] == ["replay", "observed"]
    html = render_run_html(report)
    assert "b-observed" in html
    assert "create_retouch_task" in html
