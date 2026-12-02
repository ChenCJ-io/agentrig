"""Bundled Coding Agent skill distribution and installation."""

from __future__ import annotations

from importlib import resources
from pathlib import Path

SKILL_TARGETS: dict[str, Path] = {
    "claude": Path(".claude/skills/agentrig"),
    "agents": Path(".agents/skills/agentrig"),
    "codex": Path(".codex/skills/agentrig"),
}


def read_skill_markdown() -> str:
    """Return the bundled ``SKILL.md`` text."""

    return (
        resources.files("agentrig.skills.agentrig").joinpath("SKILL.md").read_text(encoding="utf-8")
    )


def install_skill(
    root: Path,
    *,
    target: str = "agents",
    custom_dir: Path | None = None,
) -> list[Path]:
    """Install the bundled ``SKILL.md`` into one or all standard Coding Agent directories."""

    content = read_skill_markdown()
    if custom_dir is not None:
        dest = custom_dir / "SKILL.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        return [dest]

    names = list(SKILL_TARGETS.keys()) if target == "all" else [target]
    installed: list[Path] = []
    for name in names:
        if name not in SKILL_TARGETS:
            raise ValueError(
                f"unknown skill target `{name}` (expected one of {', '.join(SKILL_TARGETS)}, all)"
            )
        dest = root / SKILL_TARGETS[name] / "SKILL.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        installed.append(dest)
    return installed
