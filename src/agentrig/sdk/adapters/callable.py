"""Plain Python function adapter: ``fn(messages) -> str`` with ``@agentrig.tool``."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from .._runtime import HarnessContext
from .._tools import as_text, registered_tools
from .base import TurnOutput


class CallableAdapter:
    """Maintains conversation history and invokes a plain Python callable."""

    name = "callable"

    def __init__(self, entry: Callable[..., Any]) -> None:
        self._entry = entry
        self._messages: list[dict[str, Any]] = []
        self._accepts_context = _callable_accepts_context(entry)

    def describe(self) -> dict[str, Any]:
        return {
            "framework": "python",
            "framework_version": None,
            "tools": [spec.to_capability() for spec in registered_tools()],
            "limitations": ["callable_tools_require_agentrig_tool_decorator"],
        }

    async def run_turn(self, message: str, context: HarnessContext) -> TurnOutput:
        self._messages.append({"role": "user", "content": message})
        snapshot = [dict(item) for item in self._messages]
        if self._accepts_context:
            value = self._entry(snapshot, context)
        else:
            value = self._entry(snapshot)
        if inspect.isawaitable(value):
            value = await value
        text, usage = _unpack(value)
        self._messages.append({"role": "assistant", "content": text})
        return TurnOutput(text=text, usage=usage)

    def close(self) -> None:
        close_fn = getattr(self._entry, "close", None)
        if callable(close_fn):
            close_fn()


def _callable_accepts_context(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    positional = 0
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            return True
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            positional += 1
    return positional >= 2


def _unpack(value: Any) -> tuple[str, list[dict[str, Any]]]:
    usages: list[Any] = []
    if isinstance(value, dict):
        content = value.get("content", value.get("text"))
        usage = value.get("usage")
        usages = [usage] if isinstance(usage, dict) else list(usage or [])
    else:
        content = getattr(value, "content", value)
    text = "" if content is None else as_text(content)
    return text, [item for item in usages if isinstance(item, dict)]
