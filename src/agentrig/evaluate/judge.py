"""Optional LLM rubric judge using OpenAI-compatible structured JSON output."""

from __future__ import annotations

import json
import os
from typing import Any

from ..schema import ModelConfig, RuleResult, TurnRecord
from ..tools.simulator import ModelClient, OpenAICompatibleModelClient

_JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "passed": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["passed", "reason"],
    "additionalProperties": False,
}


async def evaluate_rubric(
    rubric: str,
    turns: list[TurnRecord],
    model_config: ModelConfig,
    *,
    client: ModelClient | None = None,
) -> RuleResult:
    """Evaluate a natural-language rubric against captured conversation turns."""

    api_key = os.environ.get(model_config.api_key_env, "")
    if not api_key:
        raise RuntimeError(
            f"judge API key missing: set environment variable `{model_config.api_key_env}`"
        )
    resolved_client: ModelClient = client or OpenAICompatibleModelClient()
    transcript = [
        {
            "turn": turn.turn,
            "user": turn.user_message,
            "tool_calls": [
                {
                    "tool": call.tool,
                    "arguments": call.arguments,
                    "result": call.result,
                    "error": call.error,
                    "source": call.source,
                }
                for call in turn.tool_calls
            ],
            "assistant": turn.assistant_message,
        }
        for turn in turns
    ]
    output = await resolved_client.generate_json(
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a strict AI agent regression judge. Evaluate whether the agent "
                    "transcript satisfies the rubric based only on the supplied evidence. "
                    'Return JSON: {"passed": true|false, "reason": "concise explanation"}.'
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {"rubric": rubric, "transcript": transcript}, ensure_ascii=False
                ),
            },
        ],
        json_schema=_JUDGE_SCHEMA,
        base_url=model_config.base_url,
        model=model_config.model,
        api_key=api_key,
        timeout=model_config.timeout,
        options=model_config.options,
    )
    payload = output.value if isinstance(output.value, dict) else {}
    passed = bool(payload.get("passed", False))
    reason = str(payload.get("reason") or ("satisfied rubric" if passed else "failed rubric"))
    return RuleResult(rule=f"rubric: {rubric}", passed=passed, detail=reason)
