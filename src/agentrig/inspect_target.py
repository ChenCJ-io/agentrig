"""Coding-Agent-friendly target inspection probe (``agentrig inspect``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .runner import inspect_target
from .schema import TargetConfig
from .tools.guard import infer_tool_risk


async def build_inspection_report(
    target: TargetConfig,
    *,
    project_root: Path,
) -> dict[str, Any]:
    """Probe *target* in an isolated harness and enrich tools with side-effect risk."""

    described = await inspect_target(target, project_root=project_root)
    runtime = described.get("runtime") or {}
    tools_out: list[dict[str, Any]] = []
    tool_risks: dict[str, str] = {}
    for raw in described.get("tools") or []:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "")
        desc = str(raw.get("description") or "")
        risk = infer_tool_risk(name, desc)
        tool_risks[name] = risk
        tools_out.append(
            {
                "name": name,
                "risk": risk,
                "description": desc,
                "input_schema": raw.get("input_schema") or {"type": "object", "properties": {}},
            }
        )

    return {
        "target": target.entry,
        "framework": runtime.get("framework") or runtime.get("adapter"),
        "framework_version": runtime.get("framework_version"),
        "adapter": runtime.get("adapter"),
        "python_version": runtime.get("python_version"),
        "tools": tools_out,
        "limitations": list(described.get("limitations") or []),
        "suggested_config": {
            "version": 1,
            "target": {
                "name": target.name,
                "entry": target.entry,
                "adapter": runtime.get("adapter") or target.adapter,
                "factory": target.factory,
            },
            "tool_mode": "replay",
            "fallback": "error",
            "guard": "read_only",
            "tool_risks": tool_risks,
        },
    }


def render_inspection_console(report: dict[str, Any]) -> str:
    fw = report.get("framework") or "unknown"
    fw_ver = report.get("framework_version")
    fw_text = f"{fw} {fw_ver}" if fw_ver else str(fw)
    lines = [
        f"AgentRig Inspect · {report.get('target')}",
        f"  Framework: {fw_text} (adapter={report.get('adapter')}, python={report.get('python_version')})",
        f"  Tools ({len(report.get('tools') or [])}):",
    ]
    for tool in report.get("tools") or []:
        risk = str(tool.get("risk") or "read").upper()
        marker = "!" if risk in {"WRITE", "DESTRUCTIVE"} else " "
        desc = str(tool.get("description") or "").splitlines()[0] if tool.get("description") else ""
        lines.append(f"   {marker} [{risk:<11}] {tool.get('name')}  {desc}")
    limitations = report.get("limitations") or []
    if limitations:
        lines.append(f"  Limitations: {', '.join(str(x) for x in limitations)}")
    return "\n".join(lines)
