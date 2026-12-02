"""Normalized JSON argument matching (exact & subset) with ignored_paths support."""

from __future__ import annotations

from copy import deepcopy
from typing import Any


def normalized_arguments(
    value: dict[str, Any],
    ignored_paths: list[str],
) -> dict[str, Any]:
    result = deepcopy(value)
    for path in ignored_paths:
        _remove_path(result, path.split("."))
    return result


def arguments_match(
    expected: dict[str, Any] | None,
    actual: dict[str, Any],
    *,
    mode: str = "exact",
    ignored_paths: list[str] | None = None,
) -> bool:
    """Return True if *actual* matches *expected* under exact or subset matching."""

    if expected is None:
        return True
    paths = ignored_paths or []
    norm_expected = normalized_arguments(expected, paths)
    norm_actual = normalized_arguments(actual, paths)
    if mode == "subset":
        return _is_subset(norm_expected, norm_actual)
    return norm_expected == norm_actual


def _is_subset(expected: Any, actual: Any) -> bool:
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(key in actual and _is_subset(val, actual[key]) for key, val in expected.items())
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) != len(actual):
            return False
        return all(_is_subset(e, a) for e, a in zip(expected, actual, strict=True))
    return bool(expected == actual)


def _remove_path(value: Any, parts: list[str]) -> None:
    if not parts:
        return
    head, *tail = parts
    if isinstance(value, dict):
        if not tail:
            value.pop(head, None)
        elif head in value:
            _remove_path(value[head], tail)
    elif isinstance(value, list):
        if head == "*":
            for item in value:
                _remove_path(item, tail)
        elif head.isdigit() and int(head) < len(value):
            _remove_path(value[int(head)], tail)
