"""Framework adapter selection; framework packages are imported lazily on demand."""

from __future__ import annotations

from typing import Any

from .base import Adapter, TurnOutput

ADAPTER_NAMES = (
    "auto",
    "agno",
    "langgraph",
    "openai_agents",
    "pydantic_ai",
    "agentscope",
    "callable",
)

__all__ = ["ADAPTER_NAMES", "Adapter", "TurnOutput", "detect_adapter", "load_adapter"]


def load_adapter(target: Any, *, adapter: str = "auto") -> Adapter:
    if adapter not in ADAPTER_NAMES:
        raise ValueError(f"unsupported adapter: {adapter}")
    name = detect_adapter(target) if adapter == "auto" else adapter
    if name == "agno":
        from .agno import AgnoAdapter

        return AgnoAdapter(target)
    if name == "langgraph":
        from .langgraph import LangGraphAdapter

        return LangGraphAdapter(target)
    if name == "openai_agents":
        from .openai_agents import OpenAIAgentsAdapter

        return OpenAIAgentsAdapter(target)
    if name == "pydantic_ai":
        from .pydantic_ai import PydanticAIAdapter

        return PydanticAIAdapter(target)
    if name == "agentscope":
        from .agentscope import AgentScopeAdapter

        return AgentScopeAdapter(target)
    if name == "callable" and callable(target):
        from .callable import CallableAdapter

        return CallableAdapter(target)
    raise TypeError(
        f"unsupported entry object {type(target).__qualname__}: expected a LangGraph graph, "
        "Agno Agent/Team, OpenAI Agents Agent, PydanticAI Agent, AgentScope Agent, "
        "or a callable(messages)"
    )


def detect_adapter(target: Any) -> str | None:
    """Detect framework from the object's MRO without importing framework packages."""

    for cls in type(target).__mro__:
        root = cls.__module__.split(".", 1)[0]
        if root == "agno" and cls.__name__ in {"Agent", "Team"}:
            return "agno"
        if root == "langgraph" and cls.__name__ == "Pregel":
            return "langgraph"
        if root == "agents" and cls.__name__ == "Agent":
            return "openai_agents"
        if root == "pydantic_ai" and cls.__name__ == "Agent":
            return "pydantic_ai"
        if root == "agentscope" and hasattr(target, "toolkit"):
            return "agentscope"
    return "callable" if callable(target) else None
