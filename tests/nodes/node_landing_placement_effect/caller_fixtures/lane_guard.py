# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

import importlib
import importlib.util
import shlex
import sys
from pathlib import Path
from typing import Any

_HOST_PATH = Path(__file__).resolve().with_name("lane_guard_host.py")


def _load_host() -> Any:
    spec = importlib.util.spec_from_file_location(
        "lane_guard_host_for_launcher", _HOST_PATH
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


host = _load_host()

Limits = host.Limits

unit_name = host.unit_name

parse_size = host.parse_size

HARD_CAP_S = host.HARD_CAP_S

GRACE_S = host.GRACE_S

DEFAULT_MEM_BYTES = host.DEFAULT_MEM_BYTES

DEFAULT_CPU_PCT = host.DEFAULT_CPU_PCT

PATH_LINE = 'export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"'

SRC_VAR = "G_SRC"

MAX_TIMEOUT_MIN = (HARD_CAP_S - GRACE_S) // 60


def host_source() -> str:
    return _HOST_PATH.read_text(encoding="utf-8")


def resolve_limits(
    timeout_s: float,
    mem_max: str | None = None,
    cpu_quota: int | None = None,
    kind: str = "lane",
) -> Any:
    """The limits for a command that may run ``timeout_s`` seconds. ``ValueError`` (a usage refusal) when the
    runtime would pass the 3 h hard cap, or the memory or CPU ask passes its ceiling."""
    runtime = int(timeout_s) + GRACE_S
    if runtime > HARD_CAP_S:
        raise ValueError(
            f"a timeout of {int(timeout_s)}s plus the {GRACE_S}s grace passes the {HARD_CAP_S}s "
            f"(3 h) hard cap; the longest allowed timeout is {MAX_TIMEOUT_MIN} minutes"
        )
    mem = parse_size(mem_max) if mem_max else DEFAULT_MEM_BYTES
    return Limits(
        runtime, mem, int(cpu_quota) if cpu_quota else DEFAULT_CPU_PCT, kind=kind
    )


def setup_line() -> str:
    """Shell: the host program's source in a shell variable (not exported). Quoted for bash and zsh."""
    return f"{SRC_VAR}={shlex.quote(host_source())}"


def run_prefix(unit: str, limits: Any, lane: str) -> str:
    """Shell words that run the command after them inside the guard. Needs ``setup_line`` first."""
    words = [
        "python3",
        "-c",
        f'"${SRC_VAR}"',
        "run",
        "--unit",
        shlex.quote(unit),
        "--lane",
        shlex.quote(lane),
        "--runtime-s",
        str(limits.runtime_s),
        "--mem-bytes",
        str(limits.mem_bytes),
        "--cpu-pct",
        str(limits.cpu_pct),
        "--tasks-max",
        str(limits.tasks_max),
        "--kind",
        limits.kind,
        "--",
    ]
    return " ".join(words)


def guard_lines(unit: str, limits: Any, lane: str) -> tuple[list[str], str]:
    """(setup lines, prefix) for a run script: ``prefix + ' ' + command``."""
    return [PATH_LINE, setup_line()], run_prefix(unit, limits, lane)


def reap_script(unit: str) -> str:
    """Remote shell: stop the unit and kill everything tagged with it. Prints ``LANE-GUARD-STOP``."""
    return "\n".join(
        [
            PATH_LINE,
            setup_line(),
            f'python3 -c "${SRC_VAR}" reap --unit {shlex.quote(unit)}',
        ]
    )
