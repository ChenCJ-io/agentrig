"""LLM-powered Tool Simulator + clean OpenAI-compatible structured output client."""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from ..schema import FixtureCall, ModelConfig
from .validator import ToolResultValidator


@dataclass(frozen=True)
class ModelOutput:
    value: Any
    raw_text: str
    metadata: dict[str, Any] = field(default_factory=dict)


class ModelClient(Protocol):
    async def generate_json(
        self,
        *,
        messages: list[dict[str, str]],
        json_schema: dict[str, Any],
        base_url: str,
        model: str,
        api_key: str,
        timeout: float,
        options: dict[str, Any],
    ) -> ModelOutput: ...


_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class OpenAICompatibleModelClient:
    """OpenAI-compatible Chat Completions client with structured output negotiation & retry."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = 2,
        base_backoff: float = 0.5,
    ) -> None:
        self._transport = transport
        self._max_retries = max(0, max_retries)
        self._base_backoff = max(0.0, base_backoff)

    async def generate_json(
        self,
        *,
        messages: list[dict[str, str]],
        json_schema: dict[str, Any],
        base_url: str,
        model: str,
        api_key: str,
        timeout: float,
        options: dict[str, Any],
    ) -> ModelOutput:
        url = base_url.rstrip("/")
        if not url.endswith("/chat/completions"):
            url = f"{url}/chat/completions"

        base_payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": options.get("temperature", 0),
        }
        for key, value in options.items():
            if key not in {"temperature", "structured_output"}:
                base_payload[key] = value

        modes = self._output_modes(options.get("structured_output", True))
        client_kwargs: dict[str, Any] = {"timeout": timeout}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        fallbacks: list[str] = []
        retries_used = 0
        async with httpx.AsyncClient(**client_kwargs) as client:
            for index, mode in enumerate(modes):
                payload = self._payload_for_mode(base_payload, mode=mode, json_schema=json_schema)
                response, mode_retries = await self._post_with_retry(
                    client,
                    url=url,
                    payload=payload,
                    api_key=api_key,
                )
                retries_used += mode_retries
                has_next = index + 1 < len(modes)
                if response.status_code in {400, 422} and has_next:
                    fallbacks.append(f"http_{response.status_code}:{mode}")
                    continue
                response.raise_for_status()
                data = response.json()
                content = data["choices"][0]["message"]["content"]
                raw_text = content if isinstance(content, str) else json.dumps(content)
                try:
                    parsed = self._parse_json(raw_text)
                except (json.JSONDecodeError, TypeError):
                    if has_next:
                        fallbacks.append(f"invalid_json:{mode}")
                        continue
                    raise
                return ModelOutput(
                    value=parsed,
                    raw_text=raw_text,
                    metadata={
                        "model": data.get("model", model),
                        "usage": data.get("usage", {}),
                        "mode": mode,
                        "fallbacks": fallbacks,
                        "retries": retries_used,
                    },
                )
        raise RuntimeError("model output negotiation exhausted without a valid JSON response")

    async def _post_with_retry(
        self,
        client: httpx.AsyncClient,
        *,
        url: str,
        payload: dict[str, Any],
        api_key: str,
    ) -> tuple[httpx.Response, int]:
        headers = {"Authorization": f"Bearer {api_key}"}
        attempt = 0
        while True:
            try:
                response = await client.post(url, json=payload, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt >= self._max_retries:
                    raise
                delay = self._retry_delay(attempt, retry_after=None)
                if delay > 0:
                    await asyncio.sleep(delay)
                attempt += 1
                continue
            if response.status_code in _RETRYABLE_STATUS_CODES and attempt < self._max_retries:
                delay = self._retry_delay(attempt, retry_after=response.headers.get("Retry-After"))
                if delay > 0:
                    await asyncio.sleep(delay)
                attempt += 1
                continue
            return response, attempt

    def _retry_delay(self, attempt: int, *, retry_after: str | None) -> float:
        if retry_after:
            try:
                parsed = float(retry_after.strip())
                if parsed >= 0:
                    return min(parsed, 10.0)
            except ValueError:
                pass
        return float(min(self._base_backoff * (2.0**attempt), 8.0))

    @staticmethod
    def _output_modes(value: Any) -> list[str]:
        if value is False:
            return ["prompt_json"]
        if value == "json_object":
            return ["json_object", "prompt_json"]
        return ["json_schema", "json_object", "prompt_json"]

    @staticmethod
    def _payload_for_mode(
        base_payload: dict[str, Any],
        *,
        mode: str,
        json_schema: dict[str, Any],
    ) -> dict[str, Any]:
        payload = dict(base_payload)
        if mode == "json_schema":
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "agentrig_output",
                    "strict": True,
                    "schema": json_schema,
                },
            }
            return payload
        if mode == "json_object":
            payload["response_format"] = {"type": "json_object"}
        payload["messages"] = [
            *base_payload["messages"],
            {
                "role": "system",
                "content": (
                    "Return JSON only. The response must match this JSON Schema: "
                    f"{json.dumps(json_schema, ensure_ascii=False)}"
                ),
            },
        ]
        return payload

    @staticmethod
    def _parse_json(raw: str) -> Any:
        text = raw.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            text = "\n".join(lines[1:-1] if lines and lines[-1].startswith("```") else lines[1:])
        return json.loads(text)


_SIMULATOR_ENVELOPE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "result": {},
    },
    "required": ["result"],
    "additionalProperties": False,
}


class ToolSimulator:
    """Synthesizes plausible tool payloads when replay cassettes miss."""

    def __init__(
        self,
        config: ModelConfig,
        *,
        client: ModelClient | None = None,
        validator: ToolResultValidator | None = None,
    ) -> None:
        self._config = config
        self._client: ModelClient = client or OpenAICompatibleModelClient()
        self._validator = validator or ToolResultValidator()

    async def simulate(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        result_schema: dict[str, Any] | None = None,
        examples: list[FixtureCall] | None = None,
        history: list[dict[str, Any]] | None = None,
    ) -> Any:
        api_key = os.environ.get(self._config.api_key_env, "")
        if not api_key:
            raise RuntimeError(
                f"simulator API key missing: set environment variable `{self._config.api_key_env}`"
            )
        context: dict[str, Any] = {
            "tool": tool_name,
            "arguments": arguments,
            "result_schema": result_schema or {},
            "examples": [
                {"match": item.match, "returns": item.returns}
                for item in (examples or [])
                if item.tool == tool_name
            ][:5],
            "prior_calls": (history or [])[-6:],
        }
        output = await self._client.generate_json(
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are AgentRig Tool Simulator. Synthesize a realistic, schema-valid "
                        "tool result from the supplied tool name, arguments, schema, and prior "
                        "recorded examples. Never infer or optimize for test assertions or rubrics. "
                        'Return JSON object {"result": <tool payload>}.'
                    ),
                },
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ],
            json_schema=_SIMULATOR_ENVELOPE_SCHEMA,
            base_url=self._config.base_url,
            model=self._config.model,
            api_key=api_key,
            timeout=self._config.timeout,
            options=self._config.options,
        )
        raw = output.value
        payload = raw["result"] if isinstance(raw, dict) and "result" in raw else raw
        validation = self._validator.validate(payload, result_schema=result_schema)
        if not validation.valid:
            raise ValueError(
                f"simulated result for `{tool_name}` failed validation: {'; '.join(validation.errors)}"
            )
        return payload


def synthesize_guarded_stub(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    risk: str,
) -> dict[str, Any]:
    """Deterministic placeholder returned when a write/destructive tool is guarded during recording."""

    return {
        "status": "simulated_by_agentrig_guard",
        "tool": tool_name,
        "risk": risk,
        "arguments": arguments,
    }
