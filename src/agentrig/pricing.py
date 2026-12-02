"""Strict token and cost attribution (missing token fields never silently become zero)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .schema import ModelRate

_MILLION = Decimal(1_000_000)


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


def calculate_cost_usd(
    usages: list[dict[str, Any]],
    pricing: dict[str, ModelRate],
) -> float | None:
    """Compute exact USD cost only when every usage record has a known rate and tokens."""

    if not usages or not pricing:
        return None
    total = Decimal(0)
    priced_any = False
    for usage in usages:
        model = usage.get("model")
        if not isinstance(model, str) or model not in pricing:
            return None
        rate = pricing[model]
        inp = _token_count(usage, "input_tokens", "inputTokens", "prompt_tokens")
        out = _token_count(usage, "output_tokens", "outputTokens", "completion_tokens")
        if inp is None or out is None:
            return None
        cached = _cached_tokens(usage)
        if rate.cached_input_per_million is not None and cached is None:
            return None
        resolved_cached = cached or 0
        if resolved_cached > inp:
            return None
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
    return float(total) if priced_any else None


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
