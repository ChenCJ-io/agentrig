"""Unit tests for tool matching, validation, side-effect guard, controller, and pricing."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from agentrig.pricing import calculate_cost_usd, extract_usage_totals
from agentrig.schema import FixtureCall, ModelConfig, ModelRate
from agentrig.tools import (
    SideEffectGuard,
    ToolController,
    ToolResultValidator,
    ToolSimulator,
    arguments_match,
    infer_tool_risk,
)
from agentrig.tools.simulator import ModelOutput


class _FakeModelClient:
    def __init__(self, payload: Any) -> None:
        self._payload = payload
        self.calls: int = 0

    async def generate_json(self, **kwargs: Any) -> ModelOutput:
        self.calls += 1
        return ModelOutput(value=self._payload, raw_text="{}", metadata={"model": "fake"})


def test_arguments_match_exact_subset_and_ignored_paths() -> None:
    expected = {"order_id": "A1", "meta": {"ts": 100, "items": [{"id": 1, "ts": 10}]}}
    actual = {
        "order_id": "A1",
        "extra": True,
        "meta": {"ts": 999, "items": [{"id": 1, "ts": 20}]},
    }
    assert not arguments_match(
        expected, actual, mode="exact", ignored_paths=["meta.ts", "meta.items.*.ts"]
    )
    assert arguments_match(
        expected, actual, mode="subset", ignored_paths=["meta.ts", "meta.items.*.ts"]
    )
    assert arguments_match(None, actual)


def test_validator_rejects_sensitive_keys_and_schema_mismatch() -> None:
    validator = ToolResultValidator(max_bytes=512)
    ok = validator.validate({"order_id": "A1", "amount": 10}, result_schema={"type": "object"})
    assert ok.valid

    secret_res = validator.validate({"nested": {"api_key": "secret-val"}})
    assert not secret_res.valid
    assert any("sensitive" in err for err in secret_res.errors)

    schema_res = validator.validate(
        {"amount": "not-a-number"},
        result_schema={"type": "object", "properties": {"amount": {"type": "number"}}},
    )
    assert not schema_res.valid


def test_side_effect_guard_infers_risk_and_enforces_policies() -> None:
    assert infer_tool_risk("lookup_order") == "read"
    assert infer_tool_risk("create_refund") == "write"
    assert infer_tool_risk("delete_user") == "destructive"
    assert (
        infer_tool_risk("customAction", "This sends a payment with external side effect.")
        == "write"
    )

    guard = SideEffectGuard(
        "read_only",
        allow_tools=["create_refund"],
        deny_tools=["lookup_secret"],
        tool_risks={"custom_op": "destructive"},
    )
    assert guard.check_live("lookup_order").allowed
    assert guard.check_live("create_refund").allowed
    assert not guard.check_live("lookup_secret").allowed
    assert not guard.check_live("delete_order").allowed
    assert not guard.check_live("custom_op").allowed
    assert SideEffectGuard("deny_all").check_live("lookup_order").allowed is False
    assert SideEffectGuard("allow_all").check_live("delete_order").allowed is True


async def test_controller_replay_once_and_simulate_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_SIM_KEY", "test-key")
    client = _FakeModelClient({"result": {"order_id": "A999", "status": "simulated"}})
    simulator = ToolSimulator(
        ModelConfig(model="fake-sim", api_key_env="FAKE_SIM_KEY"),
        client=client,
    )
    controller = ToolController(
        mode="replay",
        fallback="simulate",
        fixtures=[
            FixtureCall(
                tool="lookup_order", match={"order_id": "A1"}, returns={"step": 1}, once=True
            ),
            FixtureCall(
                tool="lookup_order", match={"order_id": "A1"}, returns={"step": 2}, once=True
            ),
        ],
        simulator=simulator,
    )

    r1 = await controller.resolve(
        call_id="c1", turn=1, tool_name="lookup_order", arguments={"order_id": "A1"}
    )
    r2 = await controller.resolve(
        call_id="c2", turn=1, tool_name="lookup_order", arguments={"order_id": "A1"}
    )
    r3 = await controller.resolve(
        call_id="c3", turn=1, tool_name="lookup_order", arguments={"order_id": "A999"}
    )

    assert r1.action == "return" and r1.source == "replay" and r1.result == {"step": 1}
    assert r2.action == "return" and r2.source == "replay" and r2.result == {"step": 2}
    assert (
        r3.action == "return"
        and r3.source == "simulated"
        and r3.result
        == {
            "order_id": "A999",
            "status": "simulated",
        }
    )
    assert client.calls == 1
    assert controller.sources_summary() == {"replay": 2, "simulated": 1}


async def test_controller_live_read_only_allows_read_and_guards_write() -> None:
    controller = ToolController(
        mode="live",
        fallback="error",
        guard=SideEffectGuard("read_only"),
        record=False,
    )
    read_res = await controller.resolve(
        call_id="c1", turn=1, tool_name="lookup_order", arguments={"order_id": "A1"}
    )
    write_res = await controller.resolve(
        call_id="c2", turn=1, tool_name="issue_refund", arguments={"order_id": "A1"}
    )
    assert read_res.action == "execute"
    assert write_res.action == "error" and write_res.source == "blocked"

    # Recording mode stubs blocked writes instead of crashing the recording session.
    rec_controller = ToolController(
        mode="live",
        fallback="simulate",
        guard=SideEffectGuard("read_only"),
        record=True,
    )
    rec_write = await rec_controller.resolve(
        call_id="c3", turn=1, tool_name="issue_refund", arguments={"order_id": "A1"}
    )
    assert rec_write.action == "return" and rec_write.source == "simulated"
    assert len(rec_controller.recorded_fixtures) == 1


def test_pricing_strict_attribution() -> None:
    rates = {
        "m-cache": ModelRate(
            input_per_million=Decimal("2.0"),
            output_per_million=Decimal("8.0"),
            cached_input_per_million=Decimal("0.5"),
        )
    }
    # Missing cached_input_tokens when model has a cached tier must NOT silently treat as 0.
    assert (
        calculate_cost_usd(
            [{"model": "m-cache", "input_tokens": 1000, "output_tokens": 500}],
            rates,
        )
        is None
    )
    usages = [
        {
            "model": "m-cache",
            "input_tokens": 1_000_000,
            "cached_input_tokens": 200_000,
            "output_tokens": 500_000,
        }
    ]
    assert extract_usage_totals(usages) == (1_000_000, 500_000, 200_000)
    cost = calculate_cost_usd(usages, rates)
    # 800k * $2/M + 200k * $0.5/M + 500k * $8/M = 1.6 + 0.1 + 4.0 = 5.7
    assert cost == pytest.approx(5.7)
