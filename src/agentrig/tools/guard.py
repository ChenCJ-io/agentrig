"""Side-effect risk classification and live execution guard."""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

from ..schema import GuardPolicy, RiskLevel

_DESTRUCTIVE_TOKENS = frozenset(
    {
        "delete",
        "del",
        "drop",
        "destroy",
        "purge",
        "remove",
        "rm",
        "erase",
        "wipe",
        "terminate",
        "kill",
        "revoke",
        "truncate",
    }
)
_WRITE_TOKENS = frozenset(
    {
        "create",
        "add",
        "insert",
        "update",
        "edit",
        "patch",
        "put",
        "post",
        "write",
        "save",
        "set",
        "send",
        "email",
        "notify",
        "publish",
        "refund",
        "charge",
        "pay",
        "transfer",
        "cancel",
        "issue",
        "submit",
        "approve",
        "reject",
        "close",
        "mutate",
        "exec",
        "execute",
        "run",
        "deploy",
        "book",
        "place",
        "purchase",
        "revise",
        "continue",
        "open",
        "retry",
        "trigger",
        "generate",
        "dispatch",
        "apply",
        "rework",
        "modify",
        "change",
        "upload",
        "import",
        "export",
        "start",
        "stop",
        "resume",
        "abort",
    }
)
_READ_TOKENS = frozenset(
    {
        "get",
        "list",
        "lookup",
        "query",
        "search",
        "find",
        "read",
        "fetch",
        "check",
        "describe",
        "inspect",
        "show",
        "view",
        "count",
        "status",
        "verify",
        "validate",
        "calc",
        "calculate",
    }
)
_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")


def infer_tool_risk(name: str, description: str = "") -> RiskLevel:
    """Classify a tool's likely side-effect risk from its name and description."""

    ordered_tokens = _tokenize_ordered(name)
    name_tokens = set(ordered_tokens)
    lead = ordered_tokens[0] if ordered_tokens else ""

    if name_tokens & _DESTRUCTIVE_TOKENS:
        return "destructive"
    if lead in _READ_TOKENS:
        return "read"
    if name_tokens & _WRITE_TOKENS:
        return "write"
    if name_tokens & _READ_TOKENS:
        return "read"

    desc_lower = description.lower()
    if any(
        phrase in desc_lower
        for phrase in ("permanently delete", "destructive", "irreversible", "drop table")
    ):
        return "destructive"
    if any(
        phrase in desc_lower
        for phrase in ("side effect", "mutat", "modif", "creates ", "sends ", "refund", "charge")
    ):
        return "write"
    return "read"


def _tokenize_ordered(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()
    return [token for token in _TOKEN_SPLIT.split(spaced) if token]


@dataclass(frozen=True)
class GuardDecision:
    allowed: bool
    risk: RiskLevel
    reason: str = ""


class SideEffectGuard:
    """Controls which tools may execute against real external systems."""

    def __init__(
        self,
        policy: GuardPolicy = "read_only",
        *,
        allow_tools: list[str] | None = None,
        deny_tools: list[str] | None = None,
        tool_risks: dict[str, RiskLevel] | None = None,
    ) -> None:
        self.policy = policy
        self._allow = set(allow_tools or [])
        self._deny = set(deny_tools or [])
        self._risks = dict(tool_risks or {})

    def risk_of(self, tool_name: str, description: str = "") -> RiskLevel:
        if tool_name in self._risks:
            return self._risks[tool_name]
        for pattern, risk in self._risks.items():
            if _has_glob(pattern) and fnmatch.fnmatchcase(tool_name, pattern):
                return risk
        return infer_tool_risk(tool_name, description)

    def check_live(self, tool_name: str, description: str = "") -> GuardDecision:
        """Decide whether *tool_name* is permitted to execute its real implementation."""

        risk = self.risk_of(tool_name, description)
        if _matches_any(tool_name, self._deny):
            return GuardDecision(False, risk, f"tool `{tool_name}` is explicitly denied")
        if _matches_any(tool_name, self._allow):
            return GuardDecision(True, risk, "explicitly allowed")
        if self.policy == "deny_all":
            return GuardDecision(False, risk, "guard policy `deny_all` blocks live execution")
        if self.policy == "allow_all":
            return GuardDecision(True, risk, "guard policy `allow_all`")
        # Default: read_only
        if risk == "read":
            return GuardDecision(True, risk, "read-only tool allowed")
        return GuardDecision(
            False,
            risk,
            f"guard policy `read_only` blocked {risk} tool `{tool_name}`",
        )


def _has_glob(pattern: str) -> bool:
    return any(ch in pattern for ch in "*?[")


def _matches_any(tool_name: str, patterns: set[str]) -> bool:
    if tool_name in patterns:
        return True
    return any(_has_glob(pat) and fnmatch.fnmatchcase(tool_name, pat) for pat in patterns)
