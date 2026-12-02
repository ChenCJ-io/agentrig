"""AgentScope 2.x in-process adapter: intercepts Toolkit tool functions non-invasively."""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable
from typing import Any

from .._runtime import CONTROLLED, HarnessContext, active_runtime
from .._tools import ToolSpec, as_text, bind_arguments
from .base import TurnOutput, package_version


class AgentScopeAdapter:
    name = "agentscope"

    def __init__(self, agent: Any) -> None:
        self._agent = agent
        self._specs: dict[str, ToolSpec] = {}
        self._limitations: set[str] = set()
        self._restorers: list[Callable[[], None]] = []
        self._instrument(agent)

    def describe(self) -> dict[str, Any]:
        return {
            "framework": "agentscope",
            "framework_version": package_version("agentscope"),
            "tools": [self._specs[name].to_capability() for name in sorted(self._specs)],
            "limitations": sorted(self._limitations),
        }

    async def run_turn(self, message: str, context: HarnessContext) -> TurnOutput:
        del context
        msg: Any = message
        try:
            from agentscope.message import Msg

            msg = Msg(name="user", content=message, role="user")
        except ImportError:
            pass
        reply = self._agent(msg)
        if inspect.isawaitable(reply):
            reply = await reply
        text = _extract_text(reply)
        return TurnOutput(text=text, usage=[])

    def close(self) -> None:
        while self._restorers:
            restore = self._restorers.pop()
            restore()

    def _instrument(self, agent: Any) -> None:
        toolkit = getattr(agent, "toolkit", None)
        tools_map = getattr(toolkit, "tools", None) if toolkit is not None else None
        if not isinstance(tools_map, dict) or not tools_map:
            self._limitations.add("agentscope_toolkit_tools_not_found")
            return
        for name, registered in tools_map.items():
            func_attr = "original_func" if hasattr(registered, "original_func") else "func"
            original = getattr(registered, func_attr, None)
            if not callable(original):
                continue
            schema = _extract_json_schema(registered)
            spec = ToolSpec(
                name=name,
                description=str(schema.get("description") or inspect.getdoc(original) or ""),
                input_schema=schema.get("parameters")
                if isinstance(schema.get("parameters"), dict)
                else None,
            )
            self._specs[name] = spec
            self._patch_registered(registered, func_attr, spec, original)

    def _patch_registered(
        self,
        registered: Any,
        func_attr: str,
        spec: ToolSpec,
        original: Callable[..., Any],
    ) -> None:
        signature = inspect.signature(original)

        if inspect.iscoroutinefunction(original):

            async def async_wrapped(*args: Any, **kwargs: Any) -> Any:
                runtime = active_runtime()
                if runtime is None:
                    return await original(*args, **kwargs)
                bound = bind_arguments(signature, args, kwargs)
                value = await runtime.aintercept(
                    spec.name,
                    bound,
                    lambda: original(*args, **kwargs),
                    result_schema=spec.result_schema(),
                    serialize_observed=_unwrap_tool_response,
                )
                return (
                    _wrap_tool_response(value) if runtime.context.tool_mode == CONTROLLED else value
                )

            setattr(registered, func_attr, async_wrapped)
        else:

            def sync_wrapped(*args: Any, **kwargs: Any) -> Any:
                runtime = active_runtime()
                if runtime is None:
                    return original(*args, **kwargs)
                bound = bind_arguments(signature, args, kwargs)
                value = runtime.intercept(
                    spec.name,
                    bound,
                    lambda: original(*args, **kwargs),
                    result_schema=spec.result_schema(),
                    serialize_observed=_unwrap_tool_response,
                )
                return (
                    _wrap_tool_response(value) if runtime.context.tool_mode == CONTROLLED else value
                )

            setattr(registered, func_attr, sync_wrapped)

        def _restore() -> None:
            setattr(registered, func_attr, original)

        self._restorers.append(_restore)


def _extract_json_schema(registered: Any) -> dict[str, Any]:
    raw = getattr(registered, "json_schema", None)
    if isinstance(raw, dict):
        func_part = raw.get("function")
        return func_part if isinstance(func_part, dict) else raw
    return {}


def _extract_text(reply: Any) -> str:
    if reply is None:
        return ""
    get_text = getattr(reply, "get_text_content", None)
    if callable(get_text):
        text = get_text()
        if isinstance(text, str):
            return text
    content = getattr(reply, "content", reply)
    if isinstance(content, str):
        return content
    return as_text(content)


def _unwrap_tool_response(value: Any) -> Any:
    content = getattr(value, "content", None)
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
        text = content[0].get("text")
        if isinstance(text, str):
            try:
                return json.loads(text)
            except ValueError:
                return text
    return value


def _wrap_tool_response(value: Any) -> Any:
    try:
        from agentscope.tool import ToolResponse

        if isinstance(value, ToolResponse):
            return value
        return ToolResponse(content=[{"type": "text", "text": as_text(value)}])
    except ImportError:
        return value
