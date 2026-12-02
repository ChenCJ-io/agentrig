"""PydanticAI Agent adapter: intercepts registered function tools non-invasively."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from .._runtime import HarnessContext, active_runtime
from .._tools import ToolSpec, as_text, bind_arguments
from .base import TurnOutput, package_version


class PydanticAIAdapter:
    name = "pydantic_ai"

    def __init__(self, agent: Any) -> None:
        self._agent = agent
        self._specs: dict[str, ToolSpec] = {}
        self._limitations: set[str] = set()
        self._restorers: list[Callable[[], None]] = []
        self._message_history: list[Any] = []
        self._instrument(agent)

    def describe(self) -> dict[str, Any]:
        return {
            "framework": "pydantic_ai",
            "framework_version": package_version("pydantic-ai"),
            "tools": [self._specs[name].to_capability() for name in sorted(self._specs)],
            "limitations": sorted(self._limitations),
        }

    async def run_turn(self, message: str, context: HarnessContext) -> TurnOutput:
        del context
        kwargs: dict[str, Any] = {}
        if self._message_history:
            kwargs["message_history"] = self._message_history
        result = await self._agent.run(message, **kwargs)
        all_messages = getattr(result, "all_messages", None)
        if callable(all_messages):
            self._message_history = list(all_messages())
        output = getattr(result, "output", getattr(result, "data", ""))
        text = "" if output is None else as_text(output)
        return TurnOutput(text=text, usage=_usage(result, self._agent))

    def close(self) -> None:
        while self._restorers:
            restore = self._restorers.pop()
            restore()

    def _instrument(self, agent: Any) -> None:
        tools_map = _extract_tool_map(agent)
        if not tools_map:
            self._limitations.add("pydantic_ai_no_function_tools_found")
            return
        for name, tool in tools_map.items():
            func = getattr(tool, "function", None)
            if not callable(func):
                continue
            takes_ctx = bool(getattr(tool, "takes_ctx", False))
            tool_def = getattr(tool, "tool_def", None)
            params = getattr(tool_def, "parameters_json_schema", None)
            description = str(
                getattr(tool, "description", "")
                or getattr(tool_def, "description", "")
                or inspect.getdoc(func)
                or ""
            )
            spec = ToolSpec(
                name=name,
                description=description,
                input_schema=params if isinstance(params, dict) else None,
            )
            self._specs[name] = spec
            self._patch_tool(tool, spec, func, takes_ctx=takes_ctx)

    def _patch_tool(
        self,
        tool: Any,
        spec: ToolSpec,
        original: Callable[..., Any],
        *,
        takes_ctx: bool,
    ) -> None:
        signature = inspect.signature(original)

        if inspect.iscoroutinefunction(original):

            async def async_wrapped(*args: Any, **kwargs: Any) -> Any:
                runtime = active_runtime()
                if runtime is None:
                    return await original(*args, **kwargs)
                bound = _bind_without_ctx(signature, args, kwargs, takes_ctx=takes_ctx)
                return await runtime.aintercept(
                    spec.name,
                    bound,
                    lambda: original(*args, **kwargs),
                    result_schema=spec.result_schema(),
                )

            tool.function = async_wrapped
        else:

            def sync_wrapped(*args: Any, **kwargs: Any) -> Any:
                runtime = active_runtime()
                if runtime is None:
                    return original(*args, **kwargs)
                bound = _bind_without_ctx(signature, args, kwargs, takes_ctx=takes_ctx)
                return runtime.intercept(
                    spec.name,
                    bound,
                    lambda: original(*args, **kwargs),
                    result_schema=spec.result_schema(),
                )

            tool.function = sync_wrapped

        def _restore() -> None:
            tool.function = original

        self._restorers.append(_restore)


def _extract_tool_map(agent: Any) -> dict[str, Any]:
    toolset = getattr(agent, "_function_toolset", None)
    if toolset is not None and isinstance(getattr(toolset, "tools", None), dict):
        return dict(toolset.tools)
    legacy = getattr(agent, "_function_tools", None)
    if isinstance(legacy, dict):
        return dict(legacy)
    return {}


def _bind_without_ctx(
    signature: inspect.Signature,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    *,
    takes_ctx: bool,
) -> dict[str, Any]:
    bound = bind_arguments(signature, args, kwargs)
    if takes_ctx and signature.parameters:
        first_param = next(iter(signature.parameters))
        bound.pop(first_param, None)
    return bound


def _usage(result: Any, agent: Any) -> list[dict[str, Any]]:
    usage_fn = getattr(result, "usage", None)
    usage_obj = usage_fn() if callable(usage_fn) else usage_fn
    if usage_obj is None:
        return []
    entry: dict[str, Any] = {}
    for src, dst in (
        ("request_tokens", "input_tokens"),
        ("input_tokens", "input_tokens"),
        ("response_tokens", "output_tokens"),
        ("output_tokens", "output_tokens"),
        ("total_tokens", "total_tokens"),
    ):
        val = getattr(usage_obj, src, None)
        if isinstance(val, int) and dst not in entry:
            entry[dst] = val
    if not entry:
        return []
    model = getattr(agent, "model", None)
    model_name = model if isinstance(model, str) else getattr(model, "model_name", None)
    if isinstance(model_name, str) and model_name:
        entry["model"] = model_name
    return [entry]
