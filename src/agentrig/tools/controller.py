"""Unified 3-mode tool controller: replay -> simulate -> live (with side-effect guard)."""

from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass
from typing import Any

from ..schema import FallbackMode, FixtureCall, RiskLevel, ToolCallRecord, ToolMode, ToolSource
from .guard import SideEffectGuard
from .matcher import arguments_match
from .simulator import ToolSimulator, synthesize_guarded_stub
from .validator import ToolResultValidator


@dataclass(frozen=True)
class ToolResolution:
    """Decision for one intercepted tool invocation."""

    action: str  # "return" | "execute" | "error"
    source: ToolSource
    risk: RiskLevel
    result: Any = None
    error: str | None = None


class ToolController:
    """Resolves intercepted tool calls under ``replay``, ``simulate``, or ``live`` mode.

    Thread-safe so sync worker threads (e.g. LangGraph/Agno tool threads) and async
    runners share the exact same cassette consumption and recording state.
    """

    def __init__(
        self,
        *,
        mode: ToolMode = "replay",
        fallback: FallbackMode = "error",
        fixtures: list[FixtureCall] | None = None,
        ignored_paths: list[str] | None = None,
        guard: SideEffectGuard | None = None,
        simulator: ToolSimulator | None = None,
        validator: ToolResultValidator | None = None,
        record: bool = False,
        tool_descriptions: dict[str, str] | None = None,
    ) -> None:
        self.mode = mode
        self.fallback = fallback
        self.record = record
        self._fixtures = list(fixtures or [])
        self._consumed: set[int] = set()
        self._ignored_paths = list(ignored_paths or [])
        self._guard = guard or SideEffectGuard("read_only")
        self._simulator = simulator
        self._validator = validator or ToolResultValidator()
        self._descriptions = dict(tool_descriptions or {})
        self._records: list[ToolCallRecord] = []
        self._recorded_fixtures: list[FixtureCall] = []
        self._lock = threading.Lock()
        self._seq = itertools.count(1)

    @property
    def records(self) -> list[ToolCallRecord]:
        with self._lock:
            return list(self._records)

    @property
    def recorded_fixtures(self) -> list[FixtureCall]:
        with self._lock:
            return list(self._recorded_fixtures)

    def sources_summary(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for rec in self.records:
            counts[rec.source] = counts.get(rec.source, 0) + 1
        return counts

    async def resolve(
        self,
        *,
        call_id: str,
        turn: int,
        tool_name: str,
        arguments: dict[str, Any],
        result_schema: dict[str, Any] | None = None,
    ) -> ToolResolution:
        """Resolve one tool call asynchronously (used by both runner and async pytest)."""

        description = self._descriptions.get(tool_name, "")
        risk = self._guard.risk_of(tool_name, description)

        if self.mode == "replay":
            matched = self._match_fixture(tool_name, arguments)
            if matched is not None:
                return self._finalize_fixture(call_id, turn, tool_name, arguments, matched, risk)
            return await self._handle_miss(
                call_id=call_id,
                turn=turn,
                tool_name=tool_name,
                arguments=arguments,
                result_schema=result_schema,
                description=description,
                risk=risk,
            )

        if self.mode == "simulate":
            return await self._simulate_call(
                call_id=call_id,
                turn=turn,
                tool_name=tool_name,
                arguments=arguments,
                result_schema=result_schema,
                risk=risk,
            )

        # mode == "live"
        return await self._live_call(
            call_id=call_id,
            turn=turn,
            tool_name=tool_name,
            arguments=arguments,
            result_schema=result_schema,
            description=description,
            risk=risk,
        )

    def record_observed_live(
        self,
        *,
        call_id: str,
        turn: int,
        tool_name: str,
        arguments: dict[str, Any],
        result: Any = None,
        error: str | None = None,
        duration_ms: float = 0.0,
    ) -> None:
        """Record the outcome of a real tool call after ``action == 'execute'`` ran."""

        risk = self._guard.risk_of(tool_name, self._descriptions.get(tool_name, ""))
        source: ToolSource = "error" if error else "live"
        with self._lock:
            seq = next(self._seq)
            self._records.append(
                ToolCallRecord(
                    call_id=call_id,
                    turn=turn,
                    seq=seq,
                    tool=tool_name,
                    arguments=dict(arguments),
                    result=result,
                    error=error,
                    source=source,
                    risk=risk,
                    duration_ms=duration_ms,
                )
            )
            if self.record:
                self._recorded_fixtures.append(
                    FixtureCall(
                        tool=tool_name,
                        match=dict(arguments),
                        returns=result,
                        error=error,
                    )
                )

    def record_observed_passthrough(
        self,
        *,
        call_id: str,
        turn: int,
        tool_name: str,
        arguments: dict[str, Any],
        result: Any = None,
        error: str | None = None,
        duration_ms: float = 0.0,
    ) -> None:
        """Record a passthrough/business-layer tool call without adding it to VCR fixtures."""

        risk = self._guard.risk_of(tool_name, self._descriptions.get(tool_name, ""))
        source: ToolSource = "error" if error else "observed"
        with self._lock:
            seq = next(self._seq)
            self._records.append(
                ToolCallRecord(
                    call_id=call_id,
                    turn=turn,
                    seq=seq,
                    tool=tool_name,
                    arguments=dict(arguments),
                    result=result,
                    error=error,
                    source=source,
                    risk=risk,
                    duration_ms=duration_ms,
                )
            )

    def _match_fixture(self, tool_name: str, arguments: dict[str, Any]) -> FixtureCall | None:
        with self._lock:
            for index, fixture in enumerate(self._fixtures):
                if fixture.tool != tool_name:
                    continue
                if fixture.once and index in self._consumed:
                    continue
                if arguments_match(
                    fixture.match,
                    arguments,
                    mode=fixture.match_mode,
                    ignored_paths=self._ignored_paths,
                ):
                    if fixture.once:
                        self._consumed.add(index)
                    return fixture
        return None

    def _finalize_fixture(
        self,
        call_id: str,
        turn: int,
        tool_name: str,
        arguments: dict[str, Any],
        fixture: FixtureCall,
        risk: RiskLevel,
    ) -> ToolResolution:
        if fixture.error:
            self._append_record(
                call_id=call_id,
                turn=turn,
                tool_name=tool_name,
                arguments=arguments,
                result=None,
                error=fixture.error,
                source="replay",
                risk=risk,
            )
            return ToolResolution(action="error", source="replay", risk=risk, error=fixture.error)
        self._append_record(
            call_id=call_id,
            turn=turn,
            tool_name=tool_name,
            arguments=arguments,
            result=fixture.returns,
            error=None,
            source="replay",
            risk=risk,
        )
        return ToolResolution(action="return", source="replay", risk=risk, result=fixture.returns)

    async def _handle_miss(
        self,
        *,
        call_id: str,
        turn: int,
        tool_name: str,
        arguments: dict[str, Any],
        result_schema: dict[str, Any] | None,
        description: str,
        risk: RiskLevel,
    ) -> ToolResolution:
        if self.fallback == "simulate":
            return await self._simulate_call(
                call_id=call_id,
                turn=turn,
                tool_name=tool_name,
                arguments=arguments,
                result_schema=result_schema,
                risk=risk,
            )
        if self.fallback == "live":
            return await self._live_call(
                call_id=call_id,
                turn=turn,
                tool_name=tool_name,
                arguments=arguments,
                result_schema=result_schema,
                description=description,
                risk=risk,
            )
        message = (
            f"no fixture matched tool `{tool_name}` with arguments {arguments!r} "
            "(hint: run `agentrig record` or set `fallback: simulate`)"
        )
        self._append_record(
            call_id=call_id,
            turn=turn,
            tool_name=tool_name,
            arguments=arguments,
            result=None,
            error=message,
            source="error",
            risk=risk,
        )
        return ToolResolution(action="error", source="error", risk=risk, error=message)

    async def _simulate_call(
        self,
        *,
        call_id: str,
        turn: int,
        tool_name: str,
        arguments: dict[str, Any],
        result_schema: dict[str, Any] | None,
        risk: RiskLevel,
    ) -> ToolResolution:
        if self._simulator is None:
            if self.record:
                payload: Any = synthesize_guarded_stub(tool_name, arguments, risk=risk)
            else:
                message = (
                    f"simulator is not configured for tool `{tool_name}`; "
                    "add a `simulator:` model section to agentrig.yaml or pass `simulator=`"
                )
                self._append_record(
                    call_id=call_id,
                    turn=turn,
                    tool_name=tool_name,
                    arguments=arguments,
                    result=None,
                    error=message,
                    source="error",
                    risk=risk,
                )
                return ToolResolution(action="error", source="error", risk=risk, error=message)
        else:
            history = [
                {"tool": r.tool, "arguments": r.arguments, "result": r.result} for r in self.records
            ]
            try:
                payload = await self._simulator.simulate(
                    tool_name=tool_name,
                    arguments=arguments,
                    result_schema=result_schema,
                    examples=self._fixtures,
                    history=history,
                )
            except Exception as exc:
                message = f"simulation failed for `{tool_name}`: {exc}"
                self._append_record(
                    call_id=call_id,
                    turn=turn,
                    tool_name=tool_name,
                    arguments=arguments,
                    result=None,
                    error=message,
                    source="error",
                    risk=risk,
                )
                return ToolResolution(action="error", source="error", risk=risk, error=message)

        self._append_record(
            call_id=call_id,
            turn=turn,
            tool_name=tool_name,
            arguments=arguments,
            result=payload,
            error=None,
            source="simulated",
            risk=risk,
            save_fixture=self.record,
        )
        return ToolResolution(action="return", source="simulated", risk=risk, result=payload)

    async def _live_call(
        self,
        *,
        call_id: str,
        turn: int,
        tool_name: str,
        arguments: dict[str, Any],
        result_schema: dict[str, Any] | None,
        description: str,
        risk: RiskLevel,
    ) -> ToolResolution:
        decision = self._guard.check_live(tool_name, description)
        if decision.allowed:
            return ToolResolution(action="execute", source="live", risk=decision.risk)

        # Blocked by side-effect guard: during recording, simulate/stub safely instead of
        # mutating external state; during testing, block explicitly unless fallback=simulate.
        if self.record or self.fallback == "simulate":
            return await self._simulate_call(
                call_id=call_id,
                turn=turn,
                tool_name=tool_name,
                arguments=arguments,
                result_schema=result_schema,
                risk=decision.risk,
            )

        self._append_record(
            call_id=call_id,
            turn=turn,
            tool_name=tool_name,
            arguments=arguments,
            result=None,
            error=decision.reason,
            source="blocked",
            risk=decision.risk,
        )
        return ToolResolution(
            action="error", source="blocked", risk=decision.risk, error=decision.reason
        )

    def _append_record(
        self,
        *,
        call_id: str,
        turn: int,
        tool_name: str,
        arguments: dict[str, Any],
        result: Any,
        error: str | None,
        source: ToolSource,
        risk: RiskLevel,
        save_fixture: bool = False,
    ) -> None:
        with self._lock:
            seq = next(self._seq)
            self._records.append(
                ToolCallRecord(
                    call_id=call_id,
                    turn=turn,
                    seq=seq,
                    tool=tool_name,
                    arguments=dict(arguments),
                    result=result,
                    error=error,
                    source=source,
                    risk=risk,
                )
            )
            if save_fixture:
                self._recorded_fixtures.append(
                    FixtureCall(
                        tool=tool_name,
                        match=dict(arguments),
                        returns=result,
                        error=error,
                    )
                )
