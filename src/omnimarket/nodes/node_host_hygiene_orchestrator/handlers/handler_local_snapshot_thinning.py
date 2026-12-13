# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local snapshot thinning effect: list with tmutil, decide, delete the chosen.

Run on the Mac as a host hygiene cleanup's argv
(``python -m omnimarket.nodes.node_host_hygiene_orchestrator.handlers.handler_local_snapshot_thinning``).
The keep count and the free-space bar are required arguments that the node
overlay's cleanup declaration supplies; this module holds no setting. Any parse
error refuses the run before a single delete.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_local_snapshot_thinning import (
    ModelLocalSnapshot,
    ModelLocalSnapshotThinningRequest,
)
from omnimarket.nodes.node_host_hygiene_decision_compute.handlers.handler_local_snapshot_thinning import (
    decide_snapshot_thinning,
)

_HEADER = "Snapshots for volume group containing disk /:"
_NAME = re.compile(r"^com\.apple\.TimeMachine\.(\d{4}-\d{2}-\d{2}-\d{6})\.local$")
_MOUNTED = re.compile(r"com\.apple\.TimeMachine\.\d{4}-\d{2}-\d{2}-\d{6}\.local")
_DATE_FORMAT = "%Y-%m-%d-%H%M%S"

Runner = Callable[[tuple[str, ...]], tuple[int, str]]


class SnapshotParseError(ValueError):
    """The tmutil listing was not in the recorded shape; nothing is deleted."""


class ModelLocalSnapshotThinningResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    deleted: tuple[str, ...]
    reason: str


def parse_listlocalsnapshots(text: str) -> tuple[ModelLocalSnapshot, ...]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or lines[0] != _HEADER:
        raise SnapshotParseError(f"tmutil listing lacks its header: {text[:120]!r}")
    snapshots: list[ModelLocalSnapshot] = []
    for line in lines[1:]:
        match = _NAME.match(line)
        if match is None:
            raise SnapshotParseError(f"unparseable snapshot line: {line!r}")
        try:
            date = datetime.strptime(match.group(1), _DATE_FORMAT)
        except ValueError as exc:
            raise SnapshotParseError(f"bad snapshot date in {line!r}") from exc
        snapshots.append(ModelLocalSnapshot(name=line, date=date))
    return tuple(snapshots)


def extract_mounted_dates(mount_text: str) -> tuple[str, ...]:
    """Snapshot names that appear in ``mount`` output: the backup is mounting them."""
    return tuple(sorted(set(_MOUNTED.findall(mount_text))))


def _checked(run: Runner, argv: tuple[str, ...]) -> str:
    code, out = run(argv)
    if code != 0:
        raise RuntimeError(f"{' '.join(argv)} exited {code}: {out[:200]}")
    return out


def thin_local_snapshots(
    *,
    run: Runner,
    free_percent: float,
    keep_newest: int,
    thin_below_free_percent: float,
) -> ModelLocalSnapshotThinningResult:
    snapshots = parse_listlocalsnapshots(
        _checked(run, ("tmutil", "listlocalsnapshots", "/"))
    )
    mounted = extract_mounted_dates(_checked(run, ("mount",)))
    decision = decide_snapshot_thinning(
        ModelLocalSnapshotThinningRequest(
            snapshots=snapshots,
            free_percent=free_percent,
            keep_newest=keep_newest,
            thin_below_free_percent=thin_below_free_percent,
            mounted_names=mounted,
        )
    )
    deleted: list[str] = []
    for snap in decision.delete:
        date = snap.date.strftime(_DATE_FORMAT)
        _checked(run, ("tmutil", "deletelocalsnapshots", date))
        deleted.append(date)
    return ModelLocalSnapshotThinningResult(
        deleted=tuple(deleted), reason=decision.reason
    )


def _subprocess_run(argv: tuple[str, ...]) -> tuple[int, str]:
    proc = subprocess.run(
        argv, capture_output=True, text=True, check=False, timeout=600
    )
    return proc.returncode, proc.stdout + proc.stderr


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="local_snapshot_thinning")
    parser.add_argument("--keep-newest", type=int, required=True)
    parser.add_argument("--thin-below-free-percent", type=float, required=True)
    args = parser.parse_args(argv)
    usage = shutil.disk_usage("/")
    try:
        result = thin_local_snapshots(
            run=_subprocess_run,
            free_percent=usage.free / usage.total * 100,
            keep_newest=args.keep_newest,
            thin_below_free_percent=args.thin_below_free_percent,
        )
    except (SnapshotParseError, RuntimeError) as exc:
        sys.stderr.write(f"local snapshot thinning refused: {exc}\n")
        return 1
    sys.stdout.write(f"{result.reason}: deleted {len(result.deleted)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
