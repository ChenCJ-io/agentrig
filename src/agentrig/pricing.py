"""Strict token and cost attribution (missing token fields never silently become zero)."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .schema import ModelRate

_MILLION = Decimal(1_000_000)
_GLOB_CHARS = frozenset("*?[")


@dataclass(frozen=True)
class CostAttribution:
    """Cost attribution result preserving partial totals alongside unpriced models."""

    cost_usd: float | None
    complete: bool
    unpriced_models: list[str] = field(default_factory=list)


def extract_usage_totals(usages: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Sum ``(input_tokens, output_tokens, cached_input_tokens)`` across raw usage records."""

    input_total = 0
    output_total = 0
    cached_total = 0
    for usage in usages:
        inp = _token_count(usage, "input_tokens", "inputTokens", "prompt_tokens")
        out = _token_count(usage, "output_tokens", "outputTokens", "completion_tokens")
        cached = _cached_tokens(usage)
        if inp is not None:
            input_total += inp
        if out is not None:
            output_total += out
        if cached is not None:
            cached_total += cached
    return input_total, output_total, cached_total


def attribute_cost_usd(
    usages: list[dict[str, Any]],
    pricing: dict[str, ModelRate],
) -> CostAttribution:
    """Attribute USD cost across usage records without silently treating missing data as zero.

    When multiple models are called in a single case and only a subset is configured in
    *pricing*, priced models are still summed while unpriced models are surfaced explicitly in
    ``unpriced_models`` and ``complete=False``.
    """

    if not usages:
        return CostAttribution(cost_usd=None, complete=True, unpriced_models=[])
    if not pricing:
        return CostAttribution(cost_usd=None, complete=False, unpriced_models=[])

    total = Decimal(0)
    priced_any = False
    complete = True
    unpriced: set[str] = set()

    for usage in usages:
        model = usage.get("model")
        if not isinstance(model, str) or not model.strip():
            complete = False
            unpriced.add("<unknown>")
            continue
        rate = _resolve_rate(model, pricing)
        if rate is None:
            complete = False
            unpriced.add(model)
            continue
        inp = _token_count(usage, "input_tokens", "inputTokens", "prompt_tokens")
        out = _token_count(usage, "output_tokens", "outputTokens", "completion_tokens")
        if inp is None or out is None:
            complete = False
            continue
        cached = _cached_tokens(usage)
        if rate.cached_input_per_million is not None and cached is None:
            complete = False
            continue
        resolved_cached = cached or 0
        if resolved_cached > inp:
            complete = False
            continue
        regular_input = inp - resolved_cached
        amount = Decimal(regular_input) * rate.input_per_million
        if resolved_cached:
            cache_rate = (
                rate.cached_input_per_million
                if rate.cached_input_per_million is not None
                else rate.input_per_million
            )
            amount += Decimal(resolved_cached) * cache_rate
        amount += Decimal(out) * rate.output_per_million
        total += amount / _MILLION
        priced_any = True

    return CostAttribution(
        cost_usd=float(total) if priced_any else None,
        complete=complete and priced_any,
        unpriced_models=sorted(unpriced),
    )


def calculate_cost_usd(
    usages: list[dict[str, Any]],
    pricing: dict[str, ModelRate],
) -> float | None:
    """Compute USD cost across all usage records that have a known rate and complete tokens."""

    return attribute_cost_usd(usages, pricing).cost_usd


def _resolve_rate(model: str, pricing: dict[str, ModelRate]) -> ModelRate | None:
    exact = pricing.get(model)
    if exact is not None:
        return exact
    matches: list[tuple[int, int, ModelRate]] = []
    for pattern, rate in pricing.items():
        if not any(ch in _GLOB_CHARS for ch in pattern):
            continue
        if fnmatch.fnmatchcase(model, pattern):
            literal_len = sum(1 for ch in pattern if ch not in _GLOB_CHARS)
            matches.append((literal_len, len(pattern), rate))
    if not matches:
        return None
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return matches[0][2]


def _cached_tokens(usage: dict[str, Any]) -> int | None:
    cached = _token_count(usage, "cached_input_tokens", "cachedInputTokens")
    if cached is not None:
        return cached
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        return _token_count(details, "cached_tokens")
    return None


def _token_count(value: dict[str, Any], *keys: str) -> int | None:
    for key in keys:
        candidate = value.get(key)
        if isinstance(candidate, bool):
            continue
        if isinstance(candidate, int) and candidate >= 0:
            return candidate
    return None
