"""YAML loading, saving, and workspace discovery for AgentRig."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .schema import CaseSpec, FixtureFile, ProjectConfig, RunReport

DEFAULT_CONFIG_NAME = "agentrig.yaml"


@dataclass(frozen=True)
class LoadedCase:
    case_id: str
    path: Path
    spec: CaseSpec
    fixture: FixtureFile | None = None


def find_project_config(start: Path | None = None) -> Path | None:
    """Locate ``agentrig.yaml`` walking upward from *start* (default: cwd)."""

    cursor = (start or Path.cwd()).resolve()
    if cursor.is_file():
        return cursor
    for directory in (cursor, *cursor.parents):
        candidate = directory / DEFAULT_CONFIG_NAME
        if candidate.is_file():
            return candidate
    return None


def load_project_config(path: Path) -> ProjectConfig:
    data = _read_yaml(path)
    return ProjectConfig.model_validate(data)


def load_fixture_file(path: Path) -> FixtureFile:
    if not path.is_file():
        raise FileNotFoundError(f"fixture file not found: {path}")
    data = _read_yaml(path)
    return FixtureFile.model_validate(data)


def save_fixture_file(path: Path, fixture: FixtureFile) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = fixture.model_dump(mode="json", exclude_defaults=True)
    # Keep version and calls explicit for readability.
    ordered: dict[str, Any] = {"version": fixture.version}
    if fixture.ignored_paths:
        ordered["ignored_paths"] = list(fixture.ignored_paths)
    ordered["calls"] = payload.get("calls", [])
    path.write_text(
        yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


def save_case_file(path: Path, case: CaseSpec) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = case.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
    payload.setdefault("name", case.name)
    payload.setdefault("input", case.input)
    path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


def load_cases(
    project_root: Path,
    config: ProjectConfig,
    *,
    case_filter: str | None = None,
    explicit_paths: list[Path] | None = None,
) -> list[LoadedCase]:
    """Load YAML test cases and resolve their referenced fixture files."""

    if explicit_paths:
        paths = [p.resolve() for p in explicit_paths]
    else:
        cases_dir = (project_root / config.cases_dir).resolve()
        if not cases_dir.is_dir():
            return []
        paths = sorted(
            p for p in cases_dir.rglob("*.y*ml") if p.suffix.lower() in {".yaml", ".yml"}
        )

    loaded: list[LoadedCase] = []
    for path in paths:
        data = _read_yaml(path)
        spec = CaseSpec.model_validate(data)
        case_id = spec.id or path.stem
        if (
            case_filter
            and case_filter.lower() not in case_id.lower()
            and case_filter.lower() not in spec.name.lower()
        ):
            continue
        fixture: FixtureFile | None = None
        if spec.fixture:
            fixture_path = _resolve_fixture_path(path.parent, project_root, config, spec.fixture)
            fixture = load_fixture_file(fixture_path)
        loaded.append(LoadedCase(case_id=case_id, path=path, spec=spec, fixture=fixture))
    return loaded


def load_run_report(path_or_id: str, *, runs_dir: Path) -> RunReport:
    """Load a prior ``RunReport`` by file path, run dir, baseline name, or run_id."""

    candidate = Path(path_or_id)
    if candidate.is_file():
        return RunReport.model_validate_json(candidate.read_text(encoding="utf-8"))
    if candidate.is_dir() and (candidate / "manifest.json").is_file():
        return RunReport.model_validate_json(
            (candidate / "manifest.json").read_text(encoding="utf-8")
        )
    for sub in (runs_dir / "baselines" / path_or_id, runs_dir / path_or_id):
        manifest = sub / "manifest.json"
        if manifest.is_file():
            return RunReport.model_validate_json(manifest.read_text(encoding="utf-8"))
        json_file = sub.with_suffix(".json")
        if json_file.is_file():
            return RunReport.model_validate_json(json_file.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"baseline or run report not found: {path_or_id}")


def _resolve_fixture_path(
    case_dir: Path,
    project_root: Path,
    config: ProjectConfig,
    ref: str,
) -> Path:
    relative_to_case = (case_dir / ref).resolve()
    if relative_to_case.is_file():
        return relative_to_case
    relative_to_fixtures = (project_root / config.fixtures_dir / ref).resolve()
    if relative_to_fixtures.is_file():
        return relative_to_fixtures
    relative_to_root = (project_root / ref).resolve()
    if relative_to_root.is_file():
        return relative_to_root
    return relative_to_case


def _read_yaml(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"expected YAML mapping in {path}, got {type(raw).__name__}")
    return raw
