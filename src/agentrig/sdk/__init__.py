"""Zero-dependency SDK embedded into target Python agent environments."""

from __future__ import annotations

from ._runtime import (
    CONTROLLED,
    OBSERVE_ONLY,
    PROTOCOL,
    HarnessClosedError,
    HarnessContext,
    HarnessRuntime,
    ToolBlockedError,
    ToolRuntime,
    activate,
    active_runtime,
    current,
    jsonable,
    observe,
)
from ._tools import ToolSpec, registered_tools, tool
from .adapters import ADAPTER_NAMES, Adapter, TurnOutput, detect_adapter, load_adapter

__all__ = [
    "ADAPTER_NAMES",
    "CONTROLLED",
    "OBSERVE_ONLY",
    "PROTOCOL",
    "Adapter",
    "HarnessClosedError",
    "HarnessContext",
    "HarnessRuntime",
    "ToolBlockedError",
    "ToolRuntime",
    "ToolSpec",
    "TurnOutput",
    "activate",
    "active_runtime",
    "current",
    "detect_adapter",
    "jsonable",
    "load_adapter",
    "observe",
    "registered_tools",
    "tool",
]
