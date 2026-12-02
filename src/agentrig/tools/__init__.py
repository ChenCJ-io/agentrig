"""Controlled 3-mode tool execution: replay, simulate, and guarded live execution."""

from __future__ import annotations

from .controller import ToolController, ToolResolution
from .guard import GuardDecision, SideEffectGuard, infer_tool_risk
from .matcher import arguments_match, normalized_arguments
from .simulator import ModelClient, OpenAICompatibleModelClient, ToolSimulator
from .validator import ToolResultValidation, ToolResultValidator

__all__ = [
    "GuardDecision",
    "ModelClient",
    "OpenAICompatibleModelClient",
    "SideEffectGuard",
    "ToolController",
    "ToolResolution",
    "ToolResultValidation",
    "ToolResultValidator",
    "ToolSimulator",
    "arguments_match",
    "infer_tool_risk",
    "normalized_arguments",
]
