"""OpenAI Agents SDK adapter: intercepts FunctionTool.on_invoke_tool non-invasively."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from .._runtime import CONTROLLED, HarnessContext, active_runtime
from .._tools import ToolSpec, as_text
from .base import TurnOutput, package_version


class OpenAIAgentsAdapter:
    name = "openai_agents"

    def __init__(self, agent: Any) -> None:
        self._agent = agent
        self._specs: dict[str, ToolSpec] = {}
        self._limitations: set[str] = set()
        self._restorers: list[Callable[[], None]] = []
        self._history: list[Any] = []
        self._instrument(agent, set())

    def describe(self) -> dict[str, Any]:
        return {
            "framework": "openai_agents",
            "framework_version": package_version("openai-agents"),
            "tools": [self._specs[name].to_capability() for name in sorted(self._specs)],
            "limitations": sorted(self._limitations),
        }

    async def run_turn(self, message: str, context: HarnessContext) -> TurnOutput:
        del context
        from agents import Runner

        user_input: Any = (
            [*self._history, {"role": "user", "content": message}] if self._history else message
        )
        result = await Runner.run(self._agent, user_input)
        to_input_list = getattr(result, "to_input_list", None)
        if callable(to_input_list):
            self._history = list(to_input_list())
        final_output = getattr(result, "final_output", "")
        text = "" if final_output is None else as_text(final_output)
        return TurnOutput(text=text, usage=_usage(result, self._agent))

    def close(self) -> None:
        while self._restorers:
            restore = self._restorers.pop()
            restore()

    def _instrument(self, agent: Any, seen: set[int]) -> None:
        if id(agent) in seen:
            return
        seen.add(id(agent))
        for tool in getattr(agent, "tools", None) or []:
            on_invoke = getattr(tool, "on_invoke_tool", None)
            tool_name = getattr(tool, "name", None)
            if not callable(on_invoke) or not isinstance(tool_name, str):
                continue
            params = getattr(tool, "params_json_schema", None)
            spec = ToolSpec(
                name=tool_name,
                description=str(getattr(tool, "description", "") or ""),
                input_schema=params if isinstance(params, dict) else None,
            )
            self._specs[tool_name] = spec
            self._patch_tool(tool, spec, on_invoke)

        for handoff in getattr(agent, "handoffs", None) or []:
            nested = getattr(handoff, "agent", handoff)
            if hasattr(nested, "tools"):
                self._instrument(nested, seen)

    def _patch_tool(self, tool: Any, spec: ToolSpec, original: Callable[..., Any]) -> None:
        async def wrapped(ctx: Any, args_json: str) -> Any:
            runtime = active_runtime()
            if runtime is None:
                return await original(ctx, args_json)
            arguments = _parse_args_json(args_json)
            call_id = getattr(ctx, "tool_call_id", None)
            value = await runtime.aintercept(
                spec.name,
                arguments,
                lambda: original(ctx, args_json),
                call_id=str(call_id) if call_id else None,
                result_schema=spec.result_schema(),
                serialize_observed=_parse_if_json,
            )
            return as_text(value) if runtime.context.tool_mode == CONTROLLED else value

        tool.on_invoke_tool = wrapped

        def _restore() -> None:
            tool.on_invoke_tool = original

        self._restorers.append(_restore)


def _parse_args_json(args_json: str) -> dict[str, Any]:
    if not args_json:
        return {}
    try:
        parsed = json.loads(args_json)
    except ValueError:
        return {"raw": args_json}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def _parse_if_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _usage(result: Any, agent: Any) -> list[dict[str, Any]]:
    context_wrapper = getattr(result, "context_wrapper", None)
    usage_obj = getattr(context_wrapper, "usage", None)
    if usage_obj is None:
        return []
    entry: dict[str, Any] = {}
    for attr in ("input_tokens", "output_tokens", "total_tokens"):
        val = getattr(usage_obj, attr, None)
        if isinstance(val, int):
            entry[attr] = val
    if not entry:
        return []
    model = getattr(agent, "model", None)
    if isinstance(model, str) and model:
        entry["model"] = model
    return [entry]
