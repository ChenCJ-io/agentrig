"""Subprocess harness runner, file-backed evidence store, recording, and ATIF export."""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .canonical import canonical_hash
from .config import LoadedCase
from .evaluate import (
    decide_case_verdict,
    decide_run_verdict,
    evaluate_rubric,
    evaluate_rules,
)
from .pricing import attribute_cost_usd, extract_usage_totals
from .schema import (
    CaseResult,
    CaseSpec,
    ExpectSpec,
    FixtureCall,
    FixtureFile,
    GuardPolicy,
    ProjectConfig,
    RunReport,
    TargetConfig,
    ToolMode,
    TurnInput,
    TurnRecord,
)
from .sdk._runtime import CONTROLLED
from .tools.controller import ToolController
from .tools.guard import SideEffectGuard
from .tools.simulator import ToolSimulator

_INHERITED_ENV = (
    "HOME",
    "LOGNAME",
    "PATH",
    "SHELL",
    "TERM",
    "USER",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "APPDATA",
    "COMSPEC",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "USERNAME",
    "USERPROFILE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "all_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "DASHSCOPE_API_KEY",
)

_RETRY_BASE_DELAY_SECONDS = 0.5
_RETRY_MAX_DELAY_SECONDS = 4.0

_bundle_lock = threading.Lock()
_bundle_root: Path | None = None


class HarnessError(RuntimeError):
    """Raised when the isolated target harness fails to start or communicate."""


class HarnessProcess:
    """Manages one isolated ``python -m agentrig.sdk.harness`` subprocess."""

    def __init__(
        self,
        proc: asyncio.subprocess.Process,
        stderr_chunks: list[str],
        stderr_task: asyncio.Task[None],
    ) -> None:
        self._proc = proc
        self._stderr_chunks = stderr_chunks
        self._stderr_task = stderr_task

    @classmethod
    async def start(
        cls,
        target: TargetConfig,
        *,
        project_root: Path,
    ) -> HarnessProcess:
        python_exe = target.python or sys.executable
        cwd = (project_root / target.cwd).resolve()
        if not cwd.is_dir():
            raise HarnessError(f"target cwd does not exist: {cwd}")
        command = [
            python_exe,
            "-m",
            "agentrig.sdk.harness",
            "--entry",
            target.entry,
            "--adapter",
            target.adapter,
        ]
        if target.factory:
            command.append("--factory")

        env = _build_harness_env(target, cwd=cwd)
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(cwd),
            env=env,
        )
        stderr_chunks: list[str] = []
        stderr_task = asyncio.create_task(_drain_stderr(proc.stderr, stderr_chunks))
        return cls(proc, stderr_chunks, stderr_task)

    async def describe(self, *, timeout: float = 60.0) -> dict[str, Any]:
        await self._send({"type": "describe"})
        event = await self._read_event(timeout=timeout)
        if event.get("type") == "error":
            raise HarnessError(str(event.get("error") or self._stderr_tail()))
        if event.get("type") != "description":
            raise HarnessError(f"unexpected harness handshake event: {event!r}")
        return event

    async def run_turn(
        self,
        *,
        message: str,
        turn: int,
        case_run_id: str,
        version: str,
        initial_state: dict[str, Any],
        controller: ToolController,
        turn_state: dict[str, Any] | None = None,
        attachments: list[str] | None = None,
        timeout: float = 120.0,
    ) -> TurnRecord:
        started = time.perf_counter()
        await self._send(
            {
                "type": "chat",
                "message": message,
                "case_run_id": case_run_id,
                "version": version,
                "initial_state": initial_state,
                "turn_state": dict(turn_state or {}),
                "attachments": list(attachments or []),
                "tool_mode": CONTROLLED,
            }
        )
        usage: list[dict[str, Any]] = []
        assistant_message = ""
        error: str | None = None
        pending_live: dict[str, tuple[str, dict[str, Any], float]] = {}
        before_count = len(controller.records)

        deadline = time.monotonic() + timeout
        while True:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                event = await self._read_event(timeout=remaining)
            except TimeoutError:
                error = f"turn {turn} timed out after {timeout:.1f}s"
                break
            except HarnessError as exc:
                error = str(exc)
                break

            kind = event.get("type")
            if kind == "tool_calls":
                decisions: list[dict[str, Any]] = []
                for call in event.get("tool_calls") or []:
                    cid = str(call.get("id") or "")
                    name = str(call.get("name") or "")
                    args = call.get("arguments")
                    arguments = dict(args) if isinstance(args, dict) else {}
                    schema = call.get("result_schema")
                    res = await controller.resolve(
                        call_id=cid,
                        turn=turn,
                        tool_name=name,
                        arguments=arguments,
                        result_schema=schema if isinstance(schema, dict) else None,
                    )
                    if res.action == "execute":
                        pending_live[cid] = (name, arguments, time.perf_counter())
                        decisions.append({"tool_call_id": cid, "action": "execute"})
                    elif res.action == "error":
                        decisions.append(
                            {"tool_call_id": cid, "action": "error", "error": res.error}
                        )
                    else:
                        decisions.append(
                            {"tool_call_id": cid, "action": "return", "result": res.result}
                        )
                await self._send({"type": "tool_results", "results": decisions})
            elif kind == "tool_result_observed":
                payload = event.get("payload") or {}
                cid = str(payload.get("tool_call_id") or "")
                meta = pending_live.pop(cid, None)
                name = meta[0] if meta else str(payload.get("tool_name") or "")
                arguments = meta[1] if meta else {}
                dur = (time.perf_counter() - meta[2]) * 1000.0 if meta else 0.0
                controller.record_observed_live(
                    call_id=cid,
                    turn=turn,
                    tool_name=name,
                    arguments=arguments,
                    result=payload.get("result"),
                    error=payload.get("error"),
                    duration_ms=dur,
                )
            elif kind == "tool_observed":
                payload = event.get("payload") or {}
                cid = str(payload.get("tool_call_id") or "")
                name = str(payload.get("tool_name") or "")
                raw_args = payload.get("arguments")
                arguments = dict(raw_args) if isinstance(raw_args, dict) else {}
                raw_dur = payload.get("duration_ms")
                dur = float(raw_dur) if isinstance(raw_dur, (int, float)) else 0.0
                controller.record_observed_passthrough(
                    call_id=cid,
                    turn=turn,
                    tool_name=name,
                    arguments=arguments,
                    result=payload.get("result"),
                    error=payload.get("error"),
                    duration_ms=dur,
                )
            elif kind == "usage":
                if isinstance(event.get("usage"), dict):
                    usage.append(event["usage"])
            elif kind == "assistant_message_completed":
                assistant_message = str(event.get("text") or "")
            elif kind == "completed":
                break
            elif kind == "error":
                error = str(event.get("error") or "harness error")
                break

        turn_calls = controller.records[before_count:]
        return TurnRecord(
            turn=turn,
            user_message=message,
            attachments=list(attachments or []),
            assistant_message=assistant_message,
            tool_calls=turn_calls,
            usage=usage,
            error=error,
            duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
        )

    async def close(self) -> None:
        if self._proc.stdin is not None and not self._proc.stdin.is_closing():
            self._proc.stdin.close()
        if self._proc.returncode is None:
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=2.0)
            except TimeoutError:
                self._proc.kill()
                await self._proc.wait()
        self._stderr_task.cancel()
        try:
            await self._stderr_task
        except asyncio.CancelledError:
            pass

    async def _send(self, payload: dict[str, Any]) -> None:
        if self._proc.stdin is None:
            raise HarnessError("harness stdin unavailable")
        line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self._proc.stdin.write(line)
        await self._proc.stdin.drain()

    async def _read_event(self, *, timeout: float) -> dict[str, Any]:
        if self._proc.stdout is None:
            raise HarnessError("harness stdout unavailable")
        raw = await asyncio.wait_for(self._proc.stdout.readline(), timeout=timeout)
        if not raw:
            tail = self._stderr_tail()
            raise HarnessError(f"harness process exited unexpectedly{f': {tail}' if tail else ''}")
        text = raw.decode("utf-8", errors="replace").strip()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise HarnessError(f"invalid JSON from harness: {text[:200]}") from exc
        if not isinstance(parsed, dict):
            raise HarnessError(f"expected JSON object from harness, got {type(parsed).__name__}")
        return parsed

    def _stderr_tail(self) -> str:
        joined = "".join(self._stderr_chunks).strip()
        return joined[-600:] if len(joined) > 600 else joined


async def inspect_target(
    target: TargetConfig,
    *,
    project_root: Path,
) -> dict[str, Any]:
    """Start target in an isolated harness, probe framework and tool schemas, then exit."""

    proc = await HarnessProcess.start(target, project_root=project_root)
    try:
        return await proc.describe(timeout=target.startup_timeout)
    finally:
        await proc.close()


async def record_interaction(
    *,
    target: TargetConfig,
    project_root: Path,
    messages: list[str],
    guard: GuardPolicy = "read_only",
    allow_tools: list[str] | None = None,
    deny_tools: list[str] | None = None,
    tool_risks: dict[str, Any] | None = None,
    simulator: ToolSimulator | None = None,
    initial_state: dict[str, Any] | None = None,
    timeout: float = 120.0,
) -> tuple[dict[str, Any], list[TurnRecord], FixtureFile]:
    """Run *messages* against *target* with side-effect guard and return recorded fixtures."""

    proc = await HarnessProcess.start(target, project_root=project_root)
    try:
        described = await proc.describe(timeout=target.startup_timeout)
        descriptions = {
            str(item.get("name") or ""): str(item.get("description") or "")
            for item in (described.get("tools") or [])
            if isinstance(item, dict)
        }
        controller = ToolController(
            mode="live",
            fallback="simulate",
            guard=SideEffectGuard(
                guard,
                allow_tools=allow_tools,
                deny_tools=deny_tools,
                tool_risks=tool_risks,
            ),
            simulator=simulator,
            record=True,
            tool_descriptions=descriptions,
        )
        turns: list[TurnRecord] = []
        for idx, text in enumerate(messages, start=1):
            turn_rec = await proc.run_turn(
                message=text,
                turn=idx,
                case_run_id="record",
                version=target.version,
                initial_state=dict(initial_state or {}),
                controller=controller,
                timeout=timeout,
            )
            turns.append(turn_rec)
            if turn_rec.error:
                break
        fixture = FixtureFile(version=1, calls=controller.recorded_fixtures)
        return described, turns, fixture
    finally:
        await proc.close()


def suggest_case_from_recording(
    *,
    case_id: str,
    name: str,
    messages: list[str],
    fixture_ref: str,
    turns: list[TurnRecord],
    guard: GuardPolicy,
) -> CaseSpec:
    """Build a crisp starter ``CaseSpec`` from recorded turns."""

    tool_names = [call.tool for turn in turns for call in turn.tool_calls]
    dedup_seq = list(dict.fromkeys(tool_names))
    expect = ExpectSpec(
        tool_sequence=dedup_seq,
        max_turns=max(len(turns), 1),
    )
    case_input: str | list[str | TurnInput] = messages[0] if len(messages) == 1 else list(messages)
    return CaseSpec(
        id=case_id,
        name=name,
        input=case_input,
        fixture=fixture_ref,
        tool_mode="replay",
        guard=guard,
        expect=expect,
    )


async def run_suite(
    config: ProjectConfig,
    cases: list[LoadedCase],
    *,
    project_root: Path,
    tool_mode_override: ToolMode | None = None,
    version_override: str | None = None,
    save_baseline: str | None = None,
    persist_run: bool = True,
) -> tuple[RunReport, Path | None]:
    """Execute all loaded cases concurrently and persist run manifest + ATIF trajectories."""

    started = time.perf_counter()
    target = (
        config.target.model_copy(update={"version": version_override})
        if version_override
        else config.target
    )
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:18]
    simulator = ToolSimulator(config.simulator) if config.simulator else None

    # Probe once to discover framework & tool descriptions.
    framework: str | None = None
    tool_descriptions: dict[str, str] = {}
    probe_error: str | None = None
    try:
        described = await inspect_target(target, project_root=project_root)
        runtime_info = described.get("runtime") or {}
        if isinstance(runtime_info, dict):
            fw = runtime_info.get("framework") or runtime_info.get("adapter")
            framework = str(fw) if fw else None
        tool_descriptions = {
            str(item.get("name") or ""): str(item.get("description") or "")
            for item in (described.get("tools") or [])
            if isinstance(item, dict)
        }
    except Exception as exc:
        probe_error = str(exc)

    semaphore = asyncio.Semaphore(config.concurrency)
    budget_lock = asyncio.Lock()
    spent_cost = 0.0

    async def _run_one(loaded: LoadedCase) -> CaseResult:
        nonlocal spent_cost
        async with semaphore:
            if probe_error:
                return CaseResult(
                    case_id=loaded.case_id,
                    name=loaded.spec.name,
                    path=str(loaded.path),
                    tags=list(loaded.spec.tags),
                    verdict="inconclusive",
                    error=f"target unavailable: {probe_error}",
                )
            async with budget_lock:
                if config.max_cost_usd is not None and spent_cost >= config.max_cost_usd:
                    return CaseResult(
                        case_id=loaded.case_id,
                        name=loaded.spec.name,
                        path=str(loaded.path),
                        tags=list(loaded.spec.tags),
                        verdict="inconclusive",
                        error=f"skipped: max_cost_usd budget (${config.max_cost_usd:.4f}) exceeded",
                    )

            result = await _execute_case_with_repeat(
                config=config,
                target=target,
                loaded=loaded,
                project_root=project_root,
                run_id=run_id,
                tool_mode=tool_mode_override or loaded.spec.tool_mode or config.tool_mode,
                simulator=simulator,
                tool_descriptions=tool_descriptions,
            )
            if result.cost_usd is not None:
                async with budget_lock:
                    spent_cost += result.cost_usd
            return result

    if config.warmup and config.concurrency > 1 and len(cases) > 1:
        first_result = await _run_one(cases[0])
        rest_results = list(await asyncio.gather(*(_run_one(item) for item in cases[1:])))
        case_results = [first_result, *rest_results]
    else:
        case_results = list(await asyncio.gather(*(_run_one(item) for item in cases)))
    verdict, exit_code = decide_run_verdict([c.verdict for c in case_results])

    total_in = sum(c.input_tokens for c in case_results)
    total_out = sum(c.output_tokens for c in case_results)
    total_cached = sum(c.cached_input_tokens for c in case_results)
    costs = [c.cost_usd for c in case_results if c.cost_usd is not None]
    total_cost: float | None = round(sum(costs), 8) if costs else None
    unpriced_models = sorted({m for c in case_results for m in c.unpriced_models})
    cost_complete = (
        bool(case_results)
        and all(c.cost_complete for c in case_results)
        and not unpriced_models
        and (total_cost is not None or (total_in == 0 and total_out == 0))
    )

    report = RunReport(
        run_id=run_id,
        target=target.name,
        entry=target.entry,
        version=target.version,
        framework=framework,
        tool_mode=tool_mode_override or config.tool_mode,
        verdict=verdict,
        exit_code=exit_code,  # type: ignore[arg-type]
        cases=case_results,
        total_input_tokens=total_in,
        total_output_tokens=total_out,
        total_cached_input_tokens=total_cached,
        total_cost_usd=total_cost,
        cost_complete=cost_complete,
        unpriced_models=unpriced_models,
        elapsed_seconds=round(time.perf_counter() - started, 3),
    )
    report = report.model_copy(update={"manifest_hash": canonical_hash(report)})

    run_dir: Path | None = None
    if persist_run:
        runs_root = (project_root / config.runs_dir).resolve()
        run_dir = runs_root / run_id
        _write_run_artifacts(run_dir, report)
        if save_baseline:
            baseline_dir = runs_root / "baselines" / save_baseline
            baseline_dir.mkdir(parents=True, exist_ok=True)
            (baseline_dir / "manifest.json").write_text(
                report.model_dump_json(indent=2), encoding="utf-8"
            )
    return report, run_dir


async def _execute_case_with_retry(
    *,
    config: ProjectConfig,
    target: TargetConfig,
    loaded: LoadedCase,
    project_root: Path,
    run_id: str,
    tool_mode: ToolMode,
    simulator: ToolSimulator | None,
    tool_descriptions: dict[str, str],
) -> CaseResult:
    result = await _execute_case(
        config=config,
        target=target,
        loaded=loaded,
        project_root=project_root,
        run_id=run_id,
        tool_mode=tool_mode,
        simulator=simulator,
        tool_descriptions=tool_descriptions,
    )
    retries = 0
    while result.verdict == "inconclusive" and retries < config.retry_inconclusive:
        delay = min(_RETRY_BASE_DELAY_SECONDS * (2**retries), _RETRY_MAX_DELAY_SECONDS)
        if delay > 0:
            await asyncio.sleep(delay)
        retries += 1
        result = await _execute_case(
            config=config,
            target=target,
            loaded=loaded,
            project_root=project_root,
            run_id=f"{run_id}_retry{retries}",
            tool_mode=tool_mode,
            simulator=simulator,
            tool_descriptions=tool_descriptions,
        )
    if retries > 0:
        return result.model_copy(update={"retried": True, "retry_count": retries})
    return result


async def _execute_case_with_repeat(
    *,
    config: ProjectConfig,
    target: TargetConfig,
    loaded: LoadedCase,
    project_root: Path,
    run_id: str,
    tool_mode: ToolMode,
    simulator: ToolSimulator | None,
    tool_descriptions: dict[str, str],
) -> CaseResult:
    if config.repeat <= 1:
        return await _execute_case_with_retry(
            config=config,
            target=target,
            loaded=loaded,
            project_root=project_root,
            run_id=run_id,
            tool_mode=tool_mode,
            simulator=simulator,
            tool_descriptions=tool_descriptions,
        )
    attempts: list[CaseResult] = []
    for attempt_idx in range(1, config.repeat + 1):
        attempts.append(
            await _execute_case_with_retry(
                config=config,
                target=target,
                loaded=loaded,
                project_root=project_root,
                run_id=f"{run_id}_r{attempt_idx}",
                tool_mode=tool_mode,
                simulator=simulator,
                tool_descriptions=tool_descriptions,
            )
        )
    # Surface the first failing or inconclusive attempt while summing tokens/duration.
    primary = next(
        (a for a in attempts if a.verdict == "failed"),
        next((a for a in attempts if a.verdict == "inconclusive"), attempts[-1]),
    )
    merged_sources: dict[str, int] = {}
    for a in attempts:
        for k, v in a.sources_summary.items():
            merged_sources[k] = merged_sources.get(k, 0) + v
    costs = [a.cost_usd for a in attempts if a.cost_usd is not None]
    unpriced = sorted({m for a in attempts for m in a.unpriced_models})
    passed_attempts = sum(1 for a in attempts if a.verdict == "passed")
    flaky = 0 < passed_attempts < len(attempts)
    return primary.model_copy(
        update={
            "input_tokens": sum(a.input_tokens for a in attempts),
            "output_tokens": sum(a.output_tokens for a in attempts),
            "cached_input_tokens": sum(a.cached_input_tokens for a in attempts),
            "cost_usd": round(sum(costs), 8) if costs else None,
            "cost_complete": all(a.cost_complete for a in attempts) and not unpriced,
            "unpriced_models": unpriced,
            "duration_seconds": round(sum(a.duration_seconds for a in attempts), 3),
            "sources_summary": merged_sources,
            "attempts": len(attempts),
            "passed_attempts": passed_attempts,
            "flaky": flaky,
            "retried": any(a.retried for a in attempts),
            "retry_count": sum(a.retry_count for a in attempts),
        }
    )


async def _execute_case(
    *,
    config: ProjectConfig,
    target: TargetConfig,
    loaded: LoadedCase,
    project_root: Path,
    run_id: str,
    tool_mode: ToolMode,
    simulator: ToolSimulator | None,
    tool_descriptions: dict[str, str],
) -> CaseResult:
    started = time.perf_counter()
    fixtures: list[FixtureCall] = []
    ignored_paths: list[str] = list(config.ignored_paths)
    if loaded.fixture is not None:
        fixtures.extend(loaded.fixture.calls)
        ignored_paths.extend(loaded.fixture.ignored_paths)
    fixtures.extend(loaded.spec.fixtures)
    ignored_paths.extend(loaded.spec.ignored_paths)
    ignored_paths = list(dict.fromkeys(ignored_paths))

    fallback = loaded.spec.fallback or config.fallback
    guard_policy = loaded.spec.guard or config.guard
    initial_state = {**config.initial_state, **loaded.spec.initial_state}

    controller = ToolController(
        mode=tool_mode,
        fallback=fallback,
        fixtures=fixtures,
        ignored_paths=ignored_paths,
        guard=SideEffectGuard(
            guard_policy,
            allow_tools=config.allow_tools,
            deny_tools=config.deny_tools,
            tool_risks=config.tool_risks,
        ),
        simulator=simulator,
        tool_descriptions=tool_descriptions,
    )

    turns: list[TurnRecord] = []
    execution_error: str | None = None
    proc = await HarnessProcess.start(target, project_root=project_root)
    try:
        await proc.describe(timeout=target.startup_timeout)
        for index, turn_input in enumerate(loaded.spec.turn_inputs(), start=1):
            turn_record = await proc.run_turn(
                message=turn_input.text,
                turn=index,
                case_run_id=f"{run_id}_{loaded.case_id}",
                version=target.version,
                initial_state=initial_state,
                turn_state=turn_input.state,
                attachments=turn_input.attachments,
                controller=controller,
                timeout=config.timeout,
            )
            turns.append(turn_record)
            if turn_record.error:
                execution_error = turn_record.error
                break
    except Exception as exc:
        execution_error = str(exc)
    finally:
        await proc.close()

    usages = [u for turn in turns for u in turn.usage]
    inp, out, cached = extract_usage_totals(usages)
    cost = attribute_cost_usd(usages, config.pricing)

    rules = evaluate_rules(
        loaded.spec.expect,
        turns,
        cost_usd=cost.cost_usd,
        cost_complete=cost.complete,
        unpriced_models=cost.unpriced_models,
        ignored_paths=ignored_paths,
    )
    has_inconclusive_rule = False
    rubrics = loaded.spec.expect.all_rubrics()
    if rubrics and execution_error is None:
        if config.judge is None:
            has_inconclusive_rule = True
            execution_error = (
                "case specifies `expect.rubric` / `expect.rubrics`, "
                "but no `judge:` model is configured in agentrig.yaml"
            )
        else:
            for rubric_text in rubrics:
                try:
                    rubric_result = await evaluate_rubric(
                        rubric_text,
                        turns,
                        config.judge,
                    )
                    rules.append(rubric_result)
                except Exception as exc:
                    execution_error = f"rubric judge failed: {exc}"
                    break

    verdict = decide_case_verdict(
        rules=rules,
        execution_error=execution_error,
        has_inconclusive_rule=has_inconclusive_rule,
    )
    return CaseResult(
        case_id=loaded.case_id,
        name=loaded.spec.name,
        path=str(loaded.path),
        tags=list(loaded.spec.tags),
        verdict=verdict,
        turns=turns,
        rules=rules,
        error=execution_error,
        input_tokens=inp,
        output_tokens=out,
        cached_input_tokens=cached,
        cost_usd=cost.cost_usd,
        cost_complete=cost.complete,
        unpriced_models=cost.unpriced_models,
        duration_seconds=round(time.perf_counter() - started, 3),
        sources_summary=controller.sources_summary(),
        attempts=1,
        passed_attempts=1 if verdict == "passed" else 0,
    )


def export_atif_trajectory(case: CaseResult, *, report: RunReport) -> dict[str, Any]:
    """Export one ``CaseResult`` in ATIF-compatible JSON trajectory format."""

    steps: list[dict[str, Any]] = []
    step_id = 0
    for turn in case.turns:
        step_id += 1
        user_step: dict[str, Any] = {
            "step_id": step_id,
            "source": "user",
            "message": turn.user_message,
        }
        if turn.attachments:
            user_step["extra"] = {"attachments": list(turn.attachments)}
        steps.append(user_step)
        if turn.tool_calls or turn.assistant_message:
            step_id += 1
            step: dict[str, Any] = {
                "step_id": step_id,
                "source": "agent",
                "message": turn.assistant_message,
            }
            if turn.tool_calls:
                step["tool_calls"] = [
                    {
                        "tool_call_id": call.call_id,
                        "function_name": call.tool,
                        "arguments": call.arguments,
                    }
                    for call in turn.tool_calls
                ]
                step["observation"] = {
                    "results": [
                        {
                            "source_call_id": call.call_id,
                            "content": call.error
                            if call.error
                            else json.dumps(call.result, ensure_ascii=False, default=str),
                            "extra": {"source": call.source, "risk": call.risk},
                        }
                        for call in turn.tool_calls
                    ]
                }
            steps.append(step)

    return {
        "schema_version": "ATIF-v1.2",
        "session_id": f"{report.run_id}:{case.case_id}",
        "agent": {
            "name": report.target,
            "version": report.version,
            "extra": {"framework": report.framework, "tool_mode": report.tool_mode},
        },
        "steps": steps,
        "final_metrics": {
            "total_prompt_tokens": case.input_tokens,
            "total_completion_tokens": case.output_tokens,
            "total_cached_tokens": case.cached_input_tokens,
            "total_cost_usd": case.cost_usd,
            "extra": {"verdict": case.verdict},
        },
    }


def _write_run_artifacts(run_dir: Path, report: RunReport) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "manifest.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    traj_dir = run_dir / "trajectories"
    traj_dir.mkdir(exist_ok=True)
    for case in report.cases:
        atif = export_atif_trajectory(case, report=report)
        (traj_dir / f"{case.case_id}.atif.json").write_text(
            json.dumps(atif, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _build_harness_env(target: TargetConfig, *, cwd: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in (*_INHERITED_ENV, *target.inherit_env):
        if key in os.environ:
            env[key] = os.environ[key]
    env.update(target.env)
    sdk_root = str(_bundle_sdk())
    existing_py_path = env.get("PYTHONPATH", "")
    parts = [sdk_root, str(cwd)]
    if existing_py_path:
        parts.append(existing_py_path)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _bundle_sdk() -> Path:
    """Copy stdlib-only ``agentrig.sdk`` to a temp root so foreign venvs need not install agentrig."""

    global _bundle_root
    with _bundle_lock:
        if _bundle_root is not None and (_bundle_root / "agentrig" / "sdk").is_dir():
            return _bundle_root
        tmp = Path(tempfile.mkdtemp(prefix="agentrig-sdk-"))
        pkg_dir = tmp / "agentrig"
        pkg_dir.mkdir()
        from . import __version__

        (pkg_dir / "__init__.py").write_text(
            f'__version__ = "{__version__}"\n'
            "from .sdk import ToolBlockedError, current, observe, tool\n"
            '__all__ = ["ToolBlockedError", "__version__", "current", "observe", "tool"]\n',
            encoding="utf-8",
        )
        src_sdk = Path(__file__).parent / "sdk"
        shutil.copytree(
            src_sdk,
            pkg_dir / "sdk",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        _bundle_root = tmp
        atexit.register(shutil.rmtree, tmp, True)
        return tmp


async def _drain_stderr(
    stream: asyncio.StreamReader | None,
    chunks: list[str],
) -> None:
    if stream is None:
        return
    try:
        while True:
            data = await stream.read(4096)
            if not data:
                break
            chunks.append(data.decode("utf-8", errors="replace"))
    except asyncio.CancelledError:
        pass
