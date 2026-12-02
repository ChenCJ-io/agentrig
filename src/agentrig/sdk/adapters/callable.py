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

    def describe(self) -> dict[str, Any]:
        return {
            "framework": "python",
            "framework_version": None,
            "tools": [spec.to_capability() for spec in registered_tools()],
            "limitations": ["callable_tools_require_agentrig_tool_decorator"],
        }

    async def run_turn(self, message: str, context: HarnessContext) -> TurnOutput:
        del context
        self._messages.append({"role": "user", "content": message})
        value = self._entry([dict(item) for item in self._messages])
        if inspect.isawaitable(value):
            value = await value
        text, usage = _unpack(value)
        self._messages.append({"role": "assistant", "content": text})
        return TurnOutput(text=text, usage=usage)

    def close(self) -> None:
        pass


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
