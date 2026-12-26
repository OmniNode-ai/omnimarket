# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The floor step as its own process, with its own memory and time limit (OMN-28003 AC12).

The ticket backfill ran in the pass's process, so one that ran out of memory or time ended the pass with it: no FILL line,
and the runners it had started were lost with the pod. The pass runs the step as a child. The child is started through
this module, which lowers its own data limit, asks the kernel to end it first when the pod is out of memory, and then
becomes the step. A child that fails is named as an unread source; the pass still counts toward the floor alarm.

    python -m omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_process <limit MiB> <command>...
"""

from __future__ import annotations

import contextlib
import os
import resource
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
    ModelFloorBackfillResult,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    ProtocolFloorKeeper,
)

READING_FILE = "floor-reading.json"
RESULT_FILE = "floor-result.json"
FAILED_REFUSAL = "backfill-failed"
STEP_FILE = "floor-step"
#: The step's parts in the order it runs them; some are skipped by a pass that derives nothing.
FLOOR_STEPS = (
    "open-changes",
    "snapshot",
    "queued-tickets",
    "clone-reads",
    "job-history",
    "derive",
    "store",
    "alarm",
)


class FloorStepClock:
    """Name the part under way in ``path`` and write each finished part's seconds to stderr."""

    def __init__(self, path: Path, now: Callable[[], datetime]) -> None:
        self._path, self._now = path, now
        self._running: tuple[str, datetime] | None = None

    def __call__(self, name: str) -> None:
        self.close()
        self._running = (name, self._now())
        self._path.write_text(name, encoding="utf-8")

    def close(self) -> None:
        if self._running is None:
            return
        name, since = self._running
        seconds = (self._now() - since).total_seconds()
        sys.stderr.write(f"STAGE backfill-step name={name} seconds={seconds:.1f}\n")
        sys.stderr.flush()
        self._running = None


def _unfinished(path: Path) -> str:
    """Which part a failed step was in and which it never reached; empty when it named none."""
    try:
        name = path.read_text(encoding="utf-8").strip()
        rest = FLOOR_STEPS[FLOOR_STEPS.index(name) :]
    except (OSError, ValueError):
        return ""
    return f" in {name}; not finished: {', '.join(rest)}"


class ModelFloorProcessSettings(BaseModel):
    """The contract's ``floor_process``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The data limit of the step's process, and of each program it runs.
    memory_limit_mib: int = Field(ge=1)


def floor_process_settings() -> ModelFloorProcessSettings:
    return ModelFloorProcessSettings.model_validate(
        load_packaged_contract_section("node_lane_fill_tick_effect", "floor_process")
    )


def isolated_floor_keeper(
    command: Sequence[str],
    settings: ModelFloorProcessSettings,
    work_dir: Path,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    ends: datetime,
    fallback: ProtocolFloorKeeper,
) -> ProtocolFloorKeeper:
    """Run ``command`` for each floor step, limited; ``fallback`` answers, deriving nothing, when it fails.

    A refused pass derives nothing and reads no clone, so it stays in this process.
    """
    reading_file, result_file = work_dir / READING_FILE, work_dir / RESULT_FILE
    step_file = work_dir / STEP_FILE

    def keep(reading: ModelFloorBackfillRequest, /) -> ModelFloorBackfillResult:
        if reading.refusal:
            return fallback(reading)
        reading_file.write_text(reading.model_dump_json(), encoding="utf-8")
        result_file.unlink(missing_ok=True)
        step_file.unlink(missing_ok=True)
        argv = [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_process",
            str(settings.memory_limit_mib),
            *command,
            "--floor-reading",
            str(reading_file),
            "--floor-result",
            str(result_file),
            "--floor-ends",
            str(int(ends.timestamp())),
        ]
        try:
            done = subprocess.run(
                argv,
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=2,  # the child's own output goes to the pod's stderr
                timeout=max(1.0, (ends - now()).total_seconds()),
                check=False,
            )
            if done.returncode == 0:
                return ModelFloorBackfillResult.model_validate_json(
                    result_file.read_text(encoding="utf-8")
                )
            why = f"the step's process ended rc={done.returncode}"
        except subprocess.TimeoutExpired:
            why = "the step's process ran out of time"
        except (OSError, ValueError) as exc:
            why = f"{type(exc).__name__}: {exc}"[:200]
        why += _unfinished(step_file)
        kept = fallback(reading.model_copy(update={"refusal": FAILED_REFUSAL}))
        return kept.model_copy(update={"unread": (f"backfill: {why}", *kept.unread)})

    return keep


def main(argv: Sequence[str]) -> None:
    """Limit this process, then become the command."""
    limit = int(argv[0]) * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_DATA, (limit, limit))
    # Raising the score needs no privilege; a system with no such file has no out-of-memory killer to steer.
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("1000", encoding="utf-8")
    os.execvp(argv[1], list(argv[1:]))


if __name__ == "__main__":
    main(sys.argv[1:])
