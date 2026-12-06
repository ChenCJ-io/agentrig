"""AgentRig: Zero-side-effect regression testing and VCR replay for Python AI agents."""

from __future__ import annotations

from .schema import FixtureCall, FixtureFile, ModelConfig, TurnInput
from .sdk import ToolBlockedError, current, observe, tool
from .session import RigSession, record, replay

__version__ = "1.0.0a0"

__all__ = [
    "FixtureCall",
    "FixtureFile",
    "ModelConfig",
    "RigSession",
    "ToolBlockedError",
    "TurnInput",
    "__version__",
    "current",
    "observe",
    "record",
    "replay",
    "tool",
]
