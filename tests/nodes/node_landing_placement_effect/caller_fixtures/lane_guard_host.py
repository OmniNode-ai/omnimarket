# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

import re

UNIT_PREFIX = "onexlane-"

HARD_CAP_S = 3 * 3600

GRACE_S = 120

GIB = 1024**3

DEFAULT_MEM_BYTES = 8 * GIB

MEM_CEILING_BYTES = 32 * GIB

DEFAULT_CPU_PCT = 400

CPU_CEILING_PCT = 1600

TASKS_MAX = 8192

KINDS = ("lane", "tests")

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGT]?)(?:i?B)?\s*$", re.IGNORECASE)

_SIZE_UNITS = {"": 1, "K": 1024, "M": 1024**2, "G": GIB, "T": 1024**4}


def parse_size(text: object) -> int:
    """``8G``, ``512M``, ``8589934592`` to bytes. Refuses anything else."""
    found = _SIZE_RE.match(str(text))
    if found is None:
        raise ValueError(f"{text!r} is not a size (use 8G, 512M or a byte count)")
    return int(float(found.group(1)) * _SIZE_UNITS[found.group(2).upper()])


def sanitize(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "-", text)


def unit_name(lane: str, run_id: str) -> str:
    """``onexlane-<lane>-<id>``: the lane name first, so ``systemctl --user`` and a reaper read it."""
    tail = sanitize(run_id).rsplit("-", 1)[-1][-12:].strip("-.") or "run"
    return f"{UNIT_PREFIX}{sanitize(lane)[:60].strip('-.')}-{tail}"


class Limits:
    """The bounds one guarded command runs under."""

    def __init__(
        self,
        runtime_s: int,
        mem_bytes: int,
        cpu_pct: int,
        tasks_max: int = TASKS_MAX,
        kind: str = "lane",
    ) -> None:
        if kind not in KINDS:
            raise ValueError(f"kind {kind!r} is not one of {KINDS}")
        if not 1 <= runtime_s <= HARD_CAP_S:
            raise ValueError(
                f"runtime {runtime_s}s is outside 1..{HARD_CAP_S}s (the hard cap is 3 h)"
            )
        if not 64 * 1024**2 <= mem_bytes <= MEM_CEILING_BYTES:
            raise ValueError(
                f"memory limit {mem_bytes} bytes is outside 64M..{MEM_CEILING_BYTES // GIB}G "
                "(the hard ceiling)"
            )
        if not 10 <= cpu_pct <= CPU_CEILING_PCT:
            raise ValueError(f"CPU quota {cpu_pct}% is outside 10..{CPU_CEILING_PCT}%")
        self.runtime_s, self.mem_bytes, self.cpu_pct = (
            int(runtime_s),
            int(mem_bytes),
            int(cpu_pct),
        )
        self.tasks_max, self.kind = int(tasks_max), kind

    def as_dict(self) -> dict[str, object]:
        return {
            "runtime_s": self.runtime_s,
            "mem_bytes": self.mem_bytes,
            "cpu_pct": self.cpu_pct,
            "tasks_max": self.tasks_max,
            "kind": self.kind,
        }
