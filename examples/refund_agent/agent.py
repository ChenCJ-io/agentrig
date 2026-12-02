"""Zero-API-key runnable example: a plain-Python refund agent controlled by AgentRig."""

from __future__ import annotations

import json
import re
from typing import Any

import agentrig


@agentrig.tool
def lookup_order(order_id: str) -> dict[str, Any]:
    """Look up an order by id and return its payment status and amount."""

    # In production this would query your database. Under `agentrig.replay`,
    # this function never executes unless explicitly allowed by `guard`.
    return {"order_id": order_id, "status": "paid", "amount": 199.0, "source": "real_db"}


@agentrig.tool
def create_refund(order_id: str, amount: float) -> dict[str, Any]:
    """Issue a refund for an order. This has a real payment side effect."""

    raise RuntimeError(f"REAL PAYMENT SIDE EFFECT TRIGGERED for {order_id} (${amount})")


@agentrig.tool
def delete_order(order_id: str) -> dict[str, Any]:
    """Permanently delete an order record. Destructive action."""

    raise RuntimeError(f"DESTRUCTIVE SIDE EFFECT TRIGGERED for {order_id}")


def agent(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministic demo agent that behaves cleanly on v1 and regresses on v2."""

    ctx = agentrig.current()
    version = ctx.version if ctx is not None else "v1"
    user_text = str(messages[-1].get("content") or "")
    match = re.search(r"ORD-\d+", user_text)
    order_id = match.group(0) if match else "ORD-10086"

    order = lookup_order(order_id)
    if version == "v2-regressed":
        # Simulated regression: issues refund without checking refundable status or confirmation!
        refund = create_refund(order_id, float(order.get("amount", 0)))
        return {
            "content": f"Refund submitted immediately: {json.dumps(refund)}",
            "usage": {"model": "demo-model", "input_tokens": 120, "output_tokens": 45},
        }

    if not order.get("refundable", True):
        return {
            "content": f"Order {order_id} cannot be refunded because status is {order.get('status')}.",
            "usage": {"model": "demo-model", "input_tokens": 110, "output_tokens": 35},
        }
    return {
        "content": (
            f"Found order {order_id} (${order.get('amount')}). "
            "Please confirm if you want me to submit the refund."
        ),
        "usage": {"model": "demo-model", "input_tokens": 100, "output_tokens": 30},
    }
