"""YAML loading, saving, and workspace discovery for AgentRig."""

from __future__ import annotations

import re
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
    case_filter: str | list[str] | None = None,
    tags: list[str] | None = None,
    exclude_tags: list[str] | None = None,
    case_ids: set[str] | None = None,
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

    compiled_filters = _compile_filter_patterns(case_filter)
    include_tags = _normalize_tags(tags)
    excluded_tags = _normalize_tags(exclude_tags)

    loaded: list[LoadedCase] = []
    for path in paths:
        data = _read_yaml(path)
        spec = CaseSpec.model_validate(data)
        case_id = spec.id or path.stem
        if case_ids is not None and case_id not in case_ids:
            continue
        if compiled_filters and not any(
            pattern.search(case_id) or pattern.search(spec.name) for pattern in compiled_filters
        ):
            continue
        case_tag_set = {tag.strip().lower() for tag in spec.tags if tag.strip()}
        if include_tags and not (case_tag_set & include_tags):
            continue
        if excluded_tags and (case_tag_set & excluded_tags):
            continue
        fixture: FixtureFile | None = None
        if spec.fixture:
            fixture_path = _resolve_fixture_path(path.parent, project_root, config, spec.fixture)
            fixture = load_fixture_file(fixture_path)
        loaded.append(LoadedCase(case_id=case_id, path=path, spec=spec, fixture=fixture))
    return loaded


def find_latest_run_manifest(runs_dir: Path) -> Path:
    """Return the most recent saved run ``manifest.json`` under *runs_dir* (excluding baselines)."""

    if not runs_dir.is_dir():
        raise FileNotFoundError(f"no saved runs found under {runs_dir}")
    candidates: list[tuple[int, str, Path]] = []
    for entry in runs_dir.iterdir():
        if not entry.is_dir() or entry.name == "baselines":
            continue
        manifest = entry / "manifest.json"
        if manifest.is_file():
            candidates.append((manifest.stat().st_mtime_ns, entry.name, manifest))
    if not candidates:
        raise FileNotFoundError(f"no saved runs found under {runs_dir}")
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[-1][2]


def load_run_report(path_or_id: str, *, runs_dir: Path) -> RunReport:
    """Load a prior ``RunReport`` by file path, run dir, baseline name, run_id, or ``last``."""

    if path_or_id in {"last", "latest"}:
        manifest = find_latest_run_manifest(runs_dir)
        return RunReport.model_validate_json(manifest.read_text(encoding="utf-8"))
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


def resolve_failed_case_ids(run_ref: str, *, runs_dir: Path) -> tuple[str, list[str]]:
    """Return ``(run_id, non_passing_case_ids)`` from a saved run for ``--rerun-failed``."""

    report = load_run_report(run_ref, runs_dir=runs_dir)
    failed_ids = [case.case_id for case in report.cases if case.verdict != "passed"]
    return report.run_id, failed_ids


def _compile_filter_patterns(case_filter: str | list[str] | None) -> list[re.Pattern[str]]:
    if not case_filter:
        return []
    raw_items = [case_filter] if isinstance(case_filter, str) else list(case_filter)
    patterns: list[re.Pattern[str]] = []
    for raw in raw_items:
        for term in _split_filter_terms(raw):
            try:
                patterns.append(re.compile(term, re.IGNORECASE))
            except re.error:
                patterns.append(re.compile(re.escape(term), re.IGNORECASE))
    return patterns


def _split_filter_terms(raw: str) -> list[str]:
    """Split comma-separated filter terms while preserving commas inside ``{m,n}`` / ``[...]``."""

    terms: list[str] = []
    current: list[str] = []
    brace_depth = 0
    bracket_depth = 0
    escaped = False
    for ch in raw:
        if escaped:
            current.append(ch)
            escaped = False
            continue
        if ch == "\\":
            current.append(ch)
            escaped = True
            continue
        if ch == "[" and brace_depth == 0:
            bracket_depth += 1
            current.append(ch)
            continue
        if ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
            current.append(ch)
            continue
        if bracket_depth == 0:
            if ch == "{":
                brace_depth += 1
                current.append(ch)
                continue
            if ch == "}" and brace_depth > 0:
                brace_depth -= 1
                current.append(ch)
                continue
            if ch == "," and brace_depth == 0:
                token = "".join(current).strip()
                if token:
                    terms.append(token)
                current = []
                continue
        current.append(ch)
    tail = "".join(current).strip()
    if tail:
        terms.append(tail)
    return terms


def _normalize_tags(tags: list[str] | None) -> set[str]:
    if not tags:
        return set()
    normalized: set[str] = set()
    for raw in tags:
        for part in raw.split(","):
            cleaned = part.strip().lower()
            if cleaned:
                normalized.add(cleaned)
    return normalized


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
