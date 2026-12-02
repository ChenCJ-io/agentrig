"""In-process Python/pytest API and multi-framework adapter tests."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agentrig
from agentrig.schema import FixtureCall
from agentrig.sdk.adapters.agentscope import AgentScopeAdapter
from agentrig.sdk.adapters.openai_agents import OpenAIAgentsAdapter
from agentrig.sdk.adapters.pydantic_ai import PydanticAIAdapter

AGENTS_DIR = Path(__file__).parent / "sdk" / "agents"


def test_pytest_replay_and_assertions_with_plain_tools(tmp_path: Path) -> None:
    side_effect_ran = False

    @agentrig.tool
    def fetch_item(sku: str) -> dict[str, Any]:
        """Fetch catalog item by SKU."""
        return {"sku": sku, "price": 99, "real": True}

    @agentrig.tool
    def charge_card(sku: str, amount: int) -> dict[str, Any]:
        """Charge customer card."""
        nonlocal side_effect_ran
        side_effect_ran = True
        return {"charged": True}

    fixture_path = tmp_path / "checkout.yaml"
    with agentrig.record(fixture_path, guard="read_only") as rec_rig:
        item = fetch_item("SKU-1")
        charge = charge_card("SKU-1", 99)

    assert item["real"] is True
    assert charge["status"] == "simulated_by_agentrig_guard"
    assert not side_effect_ran
    assert fixture_path.is_file()
    assert rec_rig.tool_names == ["fetch_item", "charge_card"]

    # Now replay strictly from the recorded cassette; neither real tool runs.
    with agentrig.replay(fixture_path) as rig:
        replayed_item = fetch_item("SKU-1")
        replayed_charge = charge_card("SKU-1", 99)

    assert replayed_item == {"sku": "SKU-1", "price": 99, "real": True}
    assert replayed_charge["tool"] == "charge_card"
    assert not side_effect_ran
    rig.assert_called("fetch_item", args={"sku": "SKU-1"}, exact=True)
    rig.assert_called_before("fetch_item", "charge_card")
    rig.assert_sequence(["fetch_item", "charge_card"])
    rig.assert_not_called("delete_user")
    rig.assert_no_errors()

    with pytest.raises(AssertionError):
        rig.assert_called_before("charge_card", "fetch_item")
    with pytest.raises(AssertionError):
        rig.assert_not_called("charge_card")


def test_in_process_langgraph_replay_and_clean_uninstall() -> None:
    pytest.importorskip("langgraph")
    if str(AGENTS_DIR) not in sys.path:
        sys.path.insert(0, str(AGENTS_DIR))
    import langgraph_refund_agent as lg_mod

    fixtures = [
        FixtureCall(
            tool="lookup_order",
            match={"order_id": "A123"},
            returns={"order_id": "A123", "amount": 42, "note": "MOCKED"},
        ),
        FixtureCall(
            tool="issue_refund",
            match={"order_id": "A123", "amount": 42},
            returns="MOCKED-REFUND",
        ),
    ]

    # Run twice back-to-back on the exact same graph object to prove close() restores cleanly.
    for _ in range(2):
        with agentrig.replay(fixtures, target=lg_mod.agent, version="baseline") as rig:
            result = lg_mod.agent.invoke({"messages": [("user", "订单 A123 帮我退款")]})
        final_text = str(result["messages"][-1].content)
        assert "REAL-TOOL-RAN" not in final_text
        assert "MOCKED" in final_text
        rig.assert_called("lookup_order", args={"order_id": "A123"})
        rig.assert_not_called("issue_refund")

    # Outside the context manager, hooks are restored so the real tool executes normally.
    unpatched = lg_mod.agent.invoke({"messages": [("user", "订单 A123 帮我退款")]})
    assert "REAL-TOOL-RAN" in str(unpatched["messages"][-1].content)


async def test_in_process_agno_replay_and_clean_uninstall() -> None:
    pytest.importorskip("agno")
    if str(AGENTS_DIR) not in sys.path:
        sys.path.insert(0, str(AGENTS_DIR))
    import agno_refund_agent as agno_mod

    fixtures = [
        FixtureCall(
            tool="lookup_order",
            match={"order_id": "A123"},
            returns={"order_id": "A123", "amount": 77, "note": "MOCKED"},
        ),
    ]
    async with agentrig.replay(fixtures, target=agno_mod.agent, version="baseline") as rig:
        out = await agno_mod.agent.arun("订单 A123 帮我退款", stream=False)

    assert "REAL-TOOL-RAN" not in str(out.content)
    assert "MOCKED" in str(out.content)
    rig.assert_called("lookup_order", args={"order_id": "A123"})
    rig.assert_not_called("issue_refund")
    assert agno_mod.agent.tool_hooks is None


async def test_openai_agents_pydantic_ai_and_agentscope_adapters_intercept_and_restore() -> None:
    # 1. OpenAI Agents SDK style object
    real_called = False

    async def orig_invoke(ctx: Any, args_json: str) -> str:
        nonlocal real_called
        real_called = True
        return "REAL"

    fake_fn_tool = SimpleNamespace(
        name="lookup_order",
        description="Look up order.",
        params_json_schema={"type": "object", "properties": {"id": {"type": "string"}}},
        on_invoke_tool=orig_invoke,
    )
    fake_oai_agent = SimpleNamespace(tools=[fake_fn_tool], handoffs=[], model="gpt-5-mini")
    oai_adapter = OpenAIAgentsAdapter(fake_oai_agent)
    assert oai_adapter.describe()["tools"][0]["name"] == "lookup_order"

    with agentrig.replay([FixtureCall(tool="lookup_order", returns={"ok": True})]) as rig:
        out = await fake_fn_tool.on_invoke_tool(SimpleNamespace(tool_call_id="c1"), '{"id": "1"}')
    assert '"ok": true' in out
    assert not real_called
    rig.assert_called("lookup_order", args={"id": "1"})
    oai_adapter.close()
    assert fake_fn_tool.on_invoke_tool is orig_invoke

    # 2. PydanticAI style object
    def orig_pyd_fn(ctx: Any, order_id: str) -> dict[str, Any]:
        nonlocal real_called
        real_called = True
        return {"real": True}

    fake_pyd_tool = SimpleNamespace(
        function=orig_pyd_fn,
        takes_ctx=True,
        description="Fetch order",
        tool_def=SimpleNamespace(parameters_json_schema={"type": "object"}, description="Fetch"),
    )
    fake_pyd_agent = SimpleNamespace(
        _function_toolset=SimpleNamespace(tools={"lookup_order": fake_pyd_tool}),
        model="gpt-5",
    )
    pyd_adapter = PydanticAIAdapter(fake_pyd_agent)
    assert pyd_adapter.describe()["tools"][0]["name"] == "lookup_order"

    with agentrig.replay([FixtureCall(tool="lookup_order", returns={"mock": 1})]) as rig2:
        res = fake_pyd_tool.function("ctx-obj", order_id="ORD-9")
    assert res == {"mock": 1}
    assert not real_called
    rig2.assert_called("lookup_order", args={"order_id": "ORD-9"})
    pyd_adapter.close()
    assert fake_pyd_tool.function is orig_pyd_fn

    # 3. AgentScope 2.x style object
    def orig_as_fn(order_id: str) -> dict[str, Any]:
        nonlocal real_called
        real_called = True
        return {"real": True}

    fake_as_tool = SimpleNamespace(
        original_func=orig_as_fn,
        json_schema={"function": {"description": "AS lookup", "parameters": {"type": "object"}}},
    )
    fake_as_agent = SimpleNamespace(toolkit=SimpleNamespace(tools={"lookup_order": fake_as_tool}))
    as_adapter = AgentScopeAdapter(fake_as_agent)
    assert as_adapter.describe()["tools"][0]["name"] == "lookup_order"

    with agentrig.replay([FixtureCall(tool="lookup_order", returns={"as_mock": 2})]) as rig3:
        res_as = fake_as_tool.original_func("ORD-7")
    assert res_as == {"as_mock": 2}
    assert not real_called
    rig3.assert_called("lookup_order", args={"order_id": "ORD-7"})
    as_adapter.close()
    assert fake_as_tool.original_func is orig_as_fn
