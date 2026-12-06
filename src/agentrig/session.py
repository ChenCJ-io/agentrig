"""In-process Python & pytest API: ``with agentrig.replay(...) as rig:``."""

from __future__ import annotations

import asyncio
import concurrent.futures
import itertools
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import TracebackType
from typing import Any

from .config import load_fixture_file, save_fixture_file
from .schema import (
    FallbackMode,
    FixtureCall,
    FixtureFile,
    GuardPolicy,
    ModelConfig,
    RiskLevel,
    ToolCallRecord,
    ToolMode,
)
from .sdk._runtime import (
    CONTROLLED,
    HarnessContext,
    ToolBlockedError,
    ToolRuntime,
    activate,
)
from .sdk.adapters import Adapter, load_adapter
from .tools.controller import ToolController
from .tools.guard import SideEffectGuard
from .tools.matcher import arguments_match
from .tools.simulator import ToolSimulator


class _LocalRuntime:
    """In-process implementation of :class:`agentrig.sdk.ToolRuntime`."""

    def __init__(self, controller: ToolController, *, version: str = "local") -> None:
        self._controller = controller
        self._seq = itertools.count(1)
        self.context = HarnessContext(
            case_run_id="in-process",
            version=version,
            tool_mode=CONTROLLED,
            turn=1,
        )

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
        cid = call_id or f"call_{next(self._seq)}"
        resolution = _run_coro_sync(
            self._controller.resolve(
                call_id=cid,
                turn=self.context.turn,
                tool_name=name,
                arguments=arguments,
                result_schema=result_schema,
            )
        )
        if resolution.action == "error":
            raise ToolBlockedError(resolution.error or f"Tool `{name}` blocked by AgentRig")
        if resolution.action != "execute":
            return resolution.result

        started = time.perf_counter()
        try:
            value = execute()
        except Exception as exc:
            self._controller.record_observed_live(
                call_id=cid,
                turn=self.context.turn,
                tool_name=name,
                arguments=arguments,
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )
            raise
        observed = serialize_observed(value) if serialize_observed is not None else value
        self._controller.record_observed_live(
            call_id=cid,
            turn=self.context.turn,
            tool_name=name,
            arguments=arguments,
            result=observed,
            duration_ms=(time.perf_counter() - started) * 1000.0,
        )
        return value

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
        cid = call_id or f"call_{next(self._seq)}"
        resolution = await self._controller.resolve(
            call_id=cid,
            turn=self.context.turn,
            tool_name=name,
            arguments=arguments,
            result_schema=result_schema,
        )
        if resolution.action == "error":
            raise ToolBlockedError(resolution.error or f"Tool `{name}` blocked by AgentRig")
        if resolution.action != "execute":
            return resolution.result

        started = time.perf_counter()
        try:
            value = await execute()
        except Exception as exc:
            self._controller.record_observed_live(
                call_id=cid,
                turn=self.context.turn,
                tool_name=name,
                arguments=arguments,
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )
            raise
        observed = serialize_observed(value) if serialize_observed is not None else value
        self._controller.record_observed_live(
            call_id=cid,
            turn=self.context.turn,
            tool_name=name,
            arguments=arguments,
            result=observed,
            duration_ms=(time.perf_counter() - started) * 1000.0,
        )
        return value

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
        cid = call_id or f"obs_{next(self._seq)}"
        self._controller.record_observed_passthrough(
            call_id=cid,
            turn=self.context.turn,
            tool_name=name,
            arguments=arguments,
            result=result,
            error=error,
            duration_ms=duration_ms,
        )


class RigSession:
    """Context manager & assertion handle returned by ``agentrig.replay`` and ``agentrig.record``."""

    def __init__(
        self,
        controller: ToolController,
        *,
        target: Any = None,
        adapter: str = "auto",
        version: str = "local",
        save_path: Path | None = None,
        ignored_paths: list[str] | None = None,
    ) -> None:
        self._controller = controller
        self._target = target
        self._adapter_name = adapter
        self._adapter: Adapter | None = None
        self._runtime = _LocalRuntime(controller, version=version)
        self._previous_runtime: ToolRuntime | None = None
        self._save_path = save_path
        self._ignored_paths = list(ignored_paths or [])

    def __enter__(self) -> RigSession:
        if self._target is not None:
            self._adapter = load_adapter(self._target, adapter=self._adapter_name)
        self._previous_runtime = activate(self._runtime)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            if exc_type is None and self._save_path is not None and self._controller.record:
                self.save_fixture(self._save_path)
        finally:
            activate(self._previous_runtime)
            if self._adapter is not None:
                self._adapter.close()
                self._adapter = None

    async def __aenter__(self) -> RigSession:
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.__exit__(exc_type, exc, tb)

    @property
    def calls(self) -> list[ToolCallRecord]:
        return self._controller.records

    @property
    def tool_names(self) -> list[str]:
        return [call.tool for call in self.calls]

    @property
    def sources_summary(self) -> dict[str, int]:
        return self._controller.sources_summary()

    def save_fixture(self, path: str | Path) -> Path:
        dest = Path(path)
        calls = self._controller.recorded_fixtures or [
            FixtureCall(
                tool=call.tool,
                match=call.arguments,
                returns=call.result,
                error=call.error,
            )
            for call in self.calls
        ]
        save_fixture_file(
            dest,
            FixtureFile(version=1, ignored_paths=self._ignored_paths, calls=calls),
        )
        return dest

    def assert_called(
        self,
        tool_name: str,
        *,
        args: dict[str, Any] | None = None,
        exact: bool = False,
    ) -> None:
        matching = [call for call in self.calls if call.tool == tool_name]
        if not matching:
            raise AssertionError(
                f"Expected tool `{tool_name}` to be called, actual calls: {self.tool_names}"
            )
        if args is not None:
            mode = "exact" if exact else "subset"
            if not any(
                arguments_match(args, call.arguments, mode=mode, ignored_paths=self._ignored_paths)
                for call in matching
            ):
                actual_args = [call.arguments for call in matching]
                raise AssertionError(
                    f"Tool `{tool_name}` was called, but arguments {actual_args!r} "
                    f"did not match expected {args!r} (mode={mode})"
                )

    def assert_not_called(self, tool_name: str) -> None:
        matching = [call for call in self.calls if call.tool == tool_name]
        if matching:
            raise AssertionError(
                f"Expected tool `{tool_name}` NOT to be called, but it was called "
                f"{len(matching)} time(s) with {[c.arguments for c in matching]!r}"
            )

    def assert_called_before(self, first: str, second: str) -> None:
        names = self.tool_names
        if first not in names:
            raise AssertionError(
                f"Expected `{first}` before `{second}`, but `{first}` was never called "
                f"(actual: {names})"
            )
        if second not in names:
            raise AssertionError(
                f"Expected `{first}` before `{second}`, but `{second}` was never called "
                f"(actual: {names})"
            )
        if names.index(first) > names.index(second):
            raise AssertionError(f"Expected `{first}` before `{second}`, actual order: {names}")

    def assert_sequence(self, expected: list[str]) -> None:
        iterator = iter(self.tool_names)
        if not all(any(item == target for item in iterator) for target in expected):
            raise AssertionError(
                f"Expected tool subsequence {expected}, actual calls: {self.tool_names}"
            )

    def assert_no_errors(self) -> None:
        errors = [call for call in self.calls if call.error]
        if errors:
            detail = "; ".join(f"{c.tool}: {c.error}" for c in errors)
            raise AssertionError(f"Expected no tool errors, got: {detail}")


def replay(
    fixture: str | Path | list[FixtureCall] | FixtureFile | None = None,
    *,
    target: Any = None,
    adapter: str = "auto",
    mode: ToolMode = "replay",
    fallback: FallbackMode = "error",
    guard: GuardPolicy = "read_only",
    allow_tools: list[str] | None = None,
    deny_tools: list[str] | None = None,
    tool_risks: dict[str, RiskLevel] | None = None,
    ignored_paths: list[str] | None = None,
    simulator: ToolSimulator | ModelConfig | None = None,
    version: str = "local",
) -> RigSession:
    """Create an in-process replay/simulate/guarded-live context for pytest or scripts."""

    calls, file_ignored = _coerce_fixtures(fixture)
    merged_ignored = list(dict.fromkeys([*file_ignored, *(ignored_paths or [])]))
    resolved_sim = ToolSimulator(simulator) if isinstance(simulator, ModelConfig) else simulator
    controller = ToolController(
        mode=mode,
        fallback=fallback,
        fixtures=calls,
        ignored_paths=merged_ignored,
        guard=SideEffectGuard(
            guard,
            allow_tools=allow_tools,
            deny_tools=deny_tools,
            tool_risks=tool_risks,
        ),
        simulator=resolved_sim,
    )
    return RigSession(
        controller,
        target=target,
        adapter=adapter,
        version=version,
        ignored_paths=merged_ignored,
    )


def record(
    save_to: str | Path,
    *,
    target: Any = None,
    adapter: str = "auto",
    guard: GuardPolicy = "read_only",
    allow_tools: list[str] | None = None,
    deny_tools: list[str] | None = None,
    tool_risks: dict[str, RiskLevel] | None = None,
    ignored_paths: list[str] | None = None,
    simulator: ToolSimulator | ModelConfig | None = None,
    version: str = "local",
) -> RigSession:
    """Record tool calls in-process (guarding write/destructive tools) and save YAML fixture."""

    resolved_sim = ToolSimulator(simulator) if isinstance(simulator, ModelConfig) else simulator
    controller = ToolController(
        mode="live",
        fallback="simulate",
        ignored_paths=ignored_paths,
        guard=SideEffectGuard(
            guard,
            allow_tools=allow_tools,
            deny_tools=deny_tools,
            tool_risks=tool_risks,
        ),
        simulator=resolved_sim,
        record=True,
    )
    return RigSession(
        controller,
        target=target,
        adapter=adapter,
        version=version,
        save_path=Path(save_to),
        ignored_paths=ignored_paths,
    )


def _coerce_fixtures(
    fixture: str | Path | list[FixtureCall] | FixtureFile | None,
) -> tuple[list[FixtureCall], list[str]]:
    if fixture is None:
        return [], []
    if isinstance(fixture, FixtureFile):
        return list(fixture.calls), list(fixture.ignored_paths)
    if isinstance(fixture, list):
        return list(fixture), []
    loaded = load_fixture_file(Path(fixture))
    return list(loaded.calls), list(loaded.ignored_paths)


def _run_coro_sync(coro: Awaitable[Any]) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_as_coroutine(coro))
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _as_coroutine(coro)).result()


async def _as_coroutine(awaitable: Awaitable[Any]) -> Any:
    return await awaitable
