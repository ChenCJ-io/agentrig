"""Harness runtime: protocol bridge, in-process hook protocol, and turn context.

This module runs inside the target agent's Python interpreter, so it must only
import from the Python standard library and stay compatible with Python 3.10+.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import IO, Any, Protocol

PROTOCOL = "agentrig.harness.v1"
CONTROLLED = "controlled"
OBSERVE_ONLY = "observe_only"

_ACTION_RETURN = "return"
_ACTION_EXECUTE = "execute"
_ACTION_ERROR = "error"


class HarnessClosedError(RuntimeError):
    """Raised when AgentRig closes the harness channel while waiting for a tool."""


class ToolBlockedError(RuntimeError):
    """Raised when AgentRig's side-effect guard blocks a tool call."""


@dataclass(frozen=True)
class HarnessContext:
    """Read-only turn context exposed via ``agentrig.sdk.current()``."""

    case_run_id: str | None = None
    version: str | None = None
    initial_state: dict[str, Any] = field(default_factory=dict)
    turn_state: dict[str, Any] = field(default_factory=dict)
    attachments: tuple[str, ...] = ()
    tool_mode: str = CONTROLLED
    turn: int = 0


@dataclass(frozen=True)
class _ToolDecision:
    action: str = _ACTION_RETURN
    result: Any = None
    error: str | None = None


class ToolRuntime(Protocol):
    """Unified runtime contract shared by subprocess harness and in-process pytest sessions."""

    context: HarnessContext

    def intercept(
        self,
        name: str,
        arguments: dict[str, Any],
        execute: Callable[[], Any],
        *,
        call_id: str | None = None,
        result_schema: dict[str, Any] | None = None,
        serialize_observed: Callable[[Any], Any] | None = None,
    ) -> Any: ...

    async def aintercept(
        self,
        name: str,
        arguments: dict[str, Any],
        execute: Callable[[], Awaitable[Any]],
        *,
        call_id: str | None = None,
        result_schema: dict[str, Any] | None = None,
        serialize_observed: Callable[[Any], Any] | None = None,
    ) -> Any: ...

    def observe(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        result: Any = None,
        error: str | None = None,
        duration_ms: float = 0.0,
        call_id: str | None = None,
    ) -> None: ...


class HarnessRuntime:
    """Subprocess JSONL tool bridge shared by all interception points in a harness process.

    In ``controlled`` mode, each tool call is forwarded to the parent AgentRig
    process, which decides per call whether to inject a controlled result
    (``action="return"``), let the real tool run and report its observed output
    (``action="execute"``), or block the call (``action="error"``).
    In ``observe_only`` mode, real tools run immediately and results are reported.
    """

    def __init__(self, output: IO[str]) -> None:
        self.context = HarnessContext()
        self._output = output
        self._write_lock = threading.Lock()
        self._pending: dict[str, Future[_ToolDecision]] = {}
        self._pending_lock = threading.Lock()
        self._sequence = itertools.count(1)
        self._closed = False

    def emit(self, event: dict[str, Any]) -> None:
        line = json.dumps(event, ensure_ascii=False, default=_json_fallback)
        with self._write_lock:
            self._output.write(line + "\n")
            self._output.flush()

    def intercept(
        self,
        name: str,
        arguments: dict[str, Any],
        execute: Callable[[], Any],
        *,
        call_id: str | None = None,
        result_schema: dict[str, Any] | None = None,
        serialize_observed: Callable[[Any], Any] | None = None,
    ) -> Any:
        """Intercept a synchronous tool call."""

        if self.context.tool_mode == CONTROLLED:
            identifier, future = self._request(name, arguments, call_id, result_schema)
            decision = future.result()
            if decision.action == _ACTION_ERROR:
                raise ToolBlockedError(decision.error or f"Tool `{name}` was blocked by AgentRig")
            if decision.action != _ACTION_EXECUTE:
                return decision.result
            return self._execute_and_report(
                identifier,
                name,
                execute,
                serialize_observed=serialize_observed,
            )

        identifier = self._announce(name, arguments, call_id, result_schema)
        return self._execute_and_report(
            identifier,
            name,
            execute,
            serialize_observed=serialize_observed,
        )

    async def aintercept(
        self,
        name: str,
        arguments: dict[str, Any],
        execute: Callable[[], Awaitable[Any]],
        *,
        call_id: str | None = None,
        result_schema: dict[str, Any] | None = None,
        serialize_observed: Callable[[Any], Any] | None = None,
    ) -> Any:
        """Intercept an async tool call without blocking the event loop."""

        if self.context.tool_mode == CONTROLLED:
            identifier, future = self._request(name, arguments, call_id, result_schema)
            decision = await asyncio.wrap_future(future)
            if decision.action == _ACTION_ERROR:
                raise ToolBlockedError(decision.error or f"Tool `{name}` was blocked by AgentRig")
            if decision.action != _ACTION_EXECUTE:
                return decision.result
            return await self._aexecute_and_report(
                identifier,
                name,
                execute,
                serialize_observed=serialize_observed,
            )

        identifier = self._announce(name, arguments, call_id, result_schema)
        return await self._aexecute_and_report(
            identifier,
            name,
            execute,
            serialize_observed=serialize_observed,
        )

    def observe(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        result: Any = None,
        error: str | None = None,
        duration_ms: float = 0.0,
        call_id: str | None = None,
    ) -> None:
        """Record a passthrough tool invocation without blocking for VCR resolution."""

        with self._pending_lock:
            identifier = self._unique_id(call_id)
        payload: dict[str, Any] = {
            "tool_call_id": identifier,
            "tool_name": name,
            "arguments": jsonable(arguments) if isinstance(arguments, dict) else {},
            "duration_ms": float(duration_ms),
        }
        if error is not None:
            payload["error"] = str(error)
        else:
            payload["result"] = jsonable(result)
        self.emit({"type": "tool_observed", "payload": payload})

    def resolve(self, results: list[Any]) -> None:
        """Deliver parent tool decisions to waiting calls."""

        for item in results:
            if not isinstance(item, dict):
                continue
            with self._pending_lock:
                future = self._pending.pop(str(item.get("tool_call_id") or ""), None)
            if future is None or future.done():
                continue
            action = str(item.get("action") or _ACTION_RETURN)
            error = item.get("error")
            if error and action == _ACTION_RETURN and "result" not in item:
                action = _ACTION_ERROR
            future.set_result(
                _ToolDecision(
                    action=action,
                    result=item.get("result"),
                    error=str(error) if error is not None else None,
                )
            )

    def close(self) -> None:
        with self._pending_lock:
            self._closed = True
            pending = list(self._pending.values())
            self._pending.clear()
        for future in pending:
            if not future.done():
                future.set_exception(HarnessClosedError("AgentRig closed the harness channel"))

    def _execute_and_report(
        self,
        identifier: str,
        name: str,
        execute: Callable[[], Any],
        *,
        serialize_observed: Callable[[Any], Any] | None,
    ) -> Any:
        try:
            value = execute()
        except Exception as exc:
            self._report(identifier, name, error=exc)
            raise
        observed = serialize_observed(value) if serialize_observed is not None else value
        self._report(identifier, name, result=observed)
        return value

    async def _aexecute_and_report(
        self,
        identifier: str,
        name: str,
        execute: Callable[[], Awaitable[Any]],
        *,
        serialize_observed: Callable[[Any], Any] | None,
    ) -> Any:
        try:
            value = await execute()
        except Exception as exc:
            self._report(identifier, name, error=exc)
            raise
        observed = serialize_observed(value) if serialize_observed is not None else value
        self._report(identifier, name, result=observed)
        return value

    def _request(
        self,
        name: str,
        arguments: dict[str, Any],
        call_id: str | None,
        result_schema: dict[str, Any] | None,
    ) -> tuple[str, Future[_ToolDecision]]:
        future: Future[_ToolDecision] = Future()
        with self._pending_lock:
            if self._closed:
                raise HarnessClosedError("AgentRig closed the harness channel")
            identifier = self._unique_id(call_id)
            self._pending[identifier] = future
        self._emit_call(identifier, name, arguments, result_schema)
        return identifier, future

    def _announce(
        self,
        name: str,
        arguments: dict[str, Any],
        call_id: str | None,
        result_schema: dict[str, Any] | None,
    ) -> str:
        with self._pending_lock:
            identifier = self._unique_id(call_id)
        self._emit_call(identifier, name, arguments, result_schema)
        return identifier

    def _emit_call(
        self,
        identifier: str,
        name: str,
        arguments: dict[str, Any],
        result_schema: dict[str, Any] | None,
    ) -> None:
        call: dict[str, Any] = {
            "id": identifier,
            "name": name,
            "arguments": jsonable(arguments) if isinstance(arguments, dict) else {},
        }
        if result_schema is not None:
            call["result_schema"] = result_schema
        self.emit({"type": "tool_calls", "tool_calls": [call]})

    def _report(
        self,
        identifier: str,
        name: str,
        *,
        result: Any = None,
        error: BaseException | None = None,
    ) -> None:
        payload: dict[str, Any] = {"tool_call_id": identifier, "tool_name": name}
        if error is not None:
            payload["error"] = f"{type(error).__name__}: {error}"
        else:
            payload["result"] = jsonable(result)
        self.emit({"type": "tool_result_observed", "payload": payload})

    def _unique_id(self, call_id: str | None) -> str:
        identifier = call_id or f"call_{next(self._sequence)}"
        if identifier in self._pending:
            identifier = f"{identifier}_{next(self._sequence)}"
        return identifier


def jsonable(value: Any) -> Any:
    """Convert any value to a JSON-compatible Python structure."""

    return json.loads(json.dumps(value, ensure_ascii=False, default=_json_fallback))


def _json_fallback(value: object) -> object:
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            return model_dump(mode="json")
        except Exception:
            pass
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    return repr(value)


_active: ToolRuntime | None = None


def activate(runtime: ToolRuntime | None) -> ToolRuntime | None:
    """Set the active tool runtime and return the previous one."""

    global _active
    previous = _active
    _active = runtime
    return previous


def active_runtime() -> ToolRuntime | None:
    return _active


def current() -> HarnessContext | None:
    """Return the active turn context when running under AgentRig, else ``None``."""

    runtime = _active
    return None if runtime is None else runtime.context


def observe(
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    result: Any = None,
    error: str | None = None,
    duration_ms: float = 0.0,
    call_id: str | None = None,
) -> None:
    """Record a passthrough tool call into the active AgentRig trajectory (no-op if inactive)."""

    runtime = _active
    if runtime is None:
        return
    runtime.observe(
        name,
        dict(arguments) if isinstance(arguments, dict) else {},
        result=result,
        error=error,
        duration_ms=duration_ms,
        call_id=call_id,
    )
