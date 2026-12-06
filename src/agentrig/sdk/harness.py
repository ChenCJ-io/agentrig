"""``python -m agentrig.sdk.harness --entry module:attribute``

Subprocess harness launched inside the target agent's own Python interpreter.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import importlib.util
import inspect
import json
import os
import platform
import queue
import sys
import threading
import traceback
from pathlib import Path
from types import ModuleType
from typing import IO, Any

from .. import __version__
from ._runtime import CONTROLLED, PROTOCOL, HarnessContext, HarnessRuntime, activate
from .adapters import ADAPTER_NAMES, Adapter, load_adapter


def main(argv: list[str] | None = None) -> int:
    protocol = _claim_stdout()
    args = _parser().parse_args(argv)
    runtime = HarnessRuntime(protocol)
    activate(runtime)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    adapter: Adapter | None = None
    startup_error: str | None = None
    try:
        adapter = load_entry_adapter(
            args.entry, adapter=args.adapter, factory=args.factory, loop=loop
        )
    except Exception as exc:
        traceback.print_exc()
        startup_error = f"harness startup failed: {type(exc).__name__}: {exc}"
    commands: queue.Queue[dict[str, Any] | None] = queue.Queue()
    threading.Thread(
        target=_read_commands,
        args=(runtime, commands),
        name="agentrig-harness-reader",
        daemon=True,
    ).start()
    turn = 0
    try:
        while (command := commands.get()) is not None:
            kind = command.get("type")
            if adapter is None:
                runtime.emit({"type": "error", "error": startup_error})
            elif kind == "describe":
                runtime.emit(describe_adapter(adapter))
            elif kind == "chat":
                turn += 1
                _run_turn(runtime, adapter, command, turn=turn, loop=loop)
            else:
                runtime.emit({"type": "error", "error": f"unsupported harness command: {kind}"})
    except (BrokenPipeError, ValueError):
        pass
    finally:
        if adapter is not None:
            adapter.close()
        activate(None)
        loop.close()
    return 0


def load_entry_adapter(
    entry: str,
    *,
    adapter: str = "auto",
    factory: bool = False,
    loop: asyncio.AbstractEventLoop | None = None,
) -> Adapter:
    target = import_entry(entry)
    if factory:
        target = target()
        if inspect.isawaitable(target):
            if loop is not None:
                target = loop.run_until_complete(target)
            else:
                target = asyncio.run(_await_target(target))
    return load_adapter(target, adapter=adapter)


async def _await_target(value: Any) -> Any:
    return await value


def import_entry(entry: str) -> Any:
    """Import ``module:attr`` or ``path/to/file.py:attr``."""

    location, separator, attribute = entry.rpartition(":")
    if not separator or not location or not attribute:
        raise ValueError("entry must use module:attribute or path/to/file.py:attribute")
    value: Any = (
        _load_file(location) if location.endswith(".py") else importlib.import_module(location)
    )
    for part in attribute.split("."):
        value = getattr(value, part)
    return value


def describe_adapter(adapter: Adapter) -> dict[str, Any]:
    described = adapter.describe()
    return {
        "type": "description",
        "protocol": PROTOCOL,
        "runtime": {
            "framework": described.get("framework"),
            "framework_version": described.get("framework_version"),
            "adapter": adapter.name,
            "harness_version": __version__,
            "python_version": platform.python_version(),
        },
        "tools": list(described.get("tools") or []),
        "limitations": list(described.get("limitations") or []),
    }


def _run_turn(
    runtime: HarnessRuntime,
    adapter: Adapter,
    command: dict[str, Any],
    *,
    turn: int,
    loop: asyncio.AbstractEventLoop,
) -> None:
    initial_state = command.get("initial_state")
    turn_state = command.get("turn_state")
    raw_attachments = command.get("attachments")
    attachments = (
        tuple(str(item) for item in raw_attachments if item is not None)
        if isinstance(raw_attachments, list)
        else ()
    )
    runtime.context = HarnessContext(
        case_run_id=_optional_text(command.get("case_run_id")),
        version=_optional_text(command.get("version")),
        initial_state=dict(initial_state) if isinstance(initial_state, dict) else {},
        turn_state=dict(turn_state) if isinstance(turn_state, dict) else {},
        attachments=attachments,
        tool_mode=str(command.get("tool_mode") or CONTROLLED),
        turn=turn,
    )
    try:
        output = loop.run_until_complete(
            adapter.run_turn(str(command.get("message") or ""), runtime.context)
        )
    except Exception as exc:
        traceback.print_exc()
        runtime.emit({"type": "error", "error": f"{type(exc).__name__}: {exc}"})
        return
    for usage in output.usage:
        runtime.emit({"type": "usage", "usage": usage})
    runtime.emit({"type": "assistant_message_completed", "text": output.text})
    runtime.emit({"type": "completed"})


def _read_commands(
    runtime: HarnessRuntime,
    commands: queue.Queue[dict[str, Any] | None],
) -> None:
    try:
        for raw in sys.stdin.buffer:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except ValueError:
                print(f"agentrig harness ignored a non-JSON command: {line[:200]}", file=sys.stderr)
                continue
            if not isinstance(value, dict):
                continue
            if value.get("type") == "tool_results":
                results = value.get("results")
                runtime.resolve(results if isinstance(results, list) else [])
            else:
                commands.put(value)
    finally:
        runtime.close()
        commands.put(None)


def _load_file(location: str) -> ModuleType:
    path = Path(location).resolve()
    name = "agentrig_entry_" + hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load entry file: {location}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _claim_stdout() -> IO[str]:
    sys.stdout.flush()
    protocol_fd = os.dup(1)
    os.dup2(2, 1)
    return os.fdopen(protocol_fd, "w", encoding="utf-8", buffering=1)


def _optional_text(value: Any) -> str | None:
    return None if value is None else str(value)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agentrig.sdk.harness",
        description="Run a Python agent under AgentRig control.",
    )
    parser.add_argument(
        "--entry",
        required=True,
        help="module:attribute or path/to/file.py:attribute of the target agent",
    )
    parser.add_argument("--adapter", choices=ADAPTER_NAMES, default="auto")
    parser.add_argument(
        "--factory",
        action="store_true",
        help="call the entry without arguments to build the agent first",
    )
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
