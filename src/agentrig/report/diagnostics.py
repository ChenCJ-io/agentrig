"""Failure diagnostics helpers for surfacing preceding tool errors in reports."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ..schema import CaseResult, ToolCallRecord


@dataclass(frozen=True)
class ToolErrorContext:
    """Concise summary of a tool call that returned an error or structured failure."""

    turn: int
    tool: str
    summary: str


def is_error_tool_call(call: ToolCallRecord) -> tuple[bool, str]:
    """Return ``(is_error, summary)`` for a tool call with exception or application-level error."""

    if call.error:
        return True, _truncate(call.error)
    err_summary = _extract_result_error(call.result)
    if err_summary is not None:
        return True, _truncate(err_summary)
    return False, ""


def extract_error_tool_contexts(
    case: CaseResult,
    *,
    limit: int = 2,
) -> list[ToolErrorContext]:
    """Extract key failing tool calls in *case* (first root-cause + most recent)."""

    found: list[ToolErrorContext] = []
    for call in case.all_tool_calls:
        is_err, summary = is_error_tool_call(call)
        if is_err:
            found.append(ToolErrorContext(turn=call.turn, tool=call.tool, summary=summary))
    if limit <= 0:
        return []
    if len(found) <= limit:
        return found
    if limit == 1:
        return [found[0]]
    return [found[0], *found[-(limit - 1) :]]


def _extract_result_error(result: Any) -> str | None:
    payload = _as_mapping(result)
    if payload is None:
        return None
    direct = _mapping_error_summary(payload)
    if direct is not None:
        return direct
    nested = _as_mapping(payload.get("content"))
    if nested is not None:
        return _mapping_error_summary(nested)
    return None


def _as_mapping(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                return None
            if isinstance(parsed, dict):
                return parsed
    return None


def _mapping_error_summary(mapping: dict[str, Any]) -> str | None:
    ok_flag = mapping.get("ok")
    success_flag = mapping.get("success")
    status_val = mapping.get("status")
    err_val = mapping.get("error")
    err_msg = mapping.get("error_message")
    code_val = mapping.get("code") or mapping.get("error_code")

    is_failure = (
        ok_flag is False
        or success_flag is False
        or (isinstance(status_val, str) and status_val.lower() in {"error", "failed"})
        or (isinstance(err_val, str) and bool(err_val.strip()))
        or (isinstance(err_val, dict) and bool(err_val))
        or (isinstance(err_msg, str) and bool(err_msg.strip()))
    )
    if not is_failure:
        return None

    parts: list[str] = []
    if ok_flag is False:
        parts.append("ok=false")
    elif success_flag is False:
        parts.append("success=false")
    if isinstance(code_val, str) and code_val.strip():
        parts.append(f"code={code_val.strip()}")
    if isinstance(err_val, str) and err_val.strip():
        parts.append(f"error={err_val.strip()}")
    elif isinstance(err_val, dict) and err_val:
        parts.append(f"error={json.dumps(err_val, ensure_ascii=False)}")
    elif isinstance(err_msg, str) and err_msg.strip():
        parts.append(f"error={err_msg.strip()}")
    elif isinstance(mapping.get("message"), str) and str(mapping["message"]).strip():
        parts.append(f"message={str(mapping['message']).strip()}")
    if not parts:
        return json.dumps(mapping, ensure_ascii=False, default=str)
    return ", ".join(parts)


def _truncate(text: str, limit: int = 180) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3] + "..."
