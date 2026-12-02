"""Framework adapter contract."""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib import metadata
from typing import Any, Protocol

from .._runtime import HarnessContext


@dataclass
class TurnOutput:
    """Final assistant response and normalized token usage for a single turn."""

    text: str
    usage: list[dict[str, Any]] = field(default_factory=list)


class Adapter(Protocol):
    name: str

    def describe(self) -> dict[str, Any]:
        """Return framework, framework_version, tools, and limitations."""
        ...

    async def run_turn(self, message: str, context: HarnessContext) -> TurnOutput: ...

    def close(self) -> None:
        """Restore any monkey-patched hooks on the wrapped agent."""
        ...


def package_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None
