# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host timer's Linear snapshot tick: it exits by the work it did, never by the node's status alone.

``python -m omnimarket.nodes.node_linear_snapshot_effect.runtime_linear_snapshot_tick --omni-home H --state-dir S``
runs the snapshot node and returns 0 only when today's ``linear-<UTC date>.json`` exists, is non-empty and holds a
non-empty ``issues`` list. A ``stale`` or ``failed`` node status, a missing file, a file of another date and an empty list
all return 1; a run with no ``LINEAR_API_KEY`` returns 3 without calling the node. The key arrives in the environment from
the host store reader the unit starts through; it is never read from a file here and never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from .handlers.handler_linear_snapshot import KEY_ENV, HandlerLinearSnapshot
from .models.model_linear_snapshot import (
    ModelLinearSnapshotRequest,
    ModelLinearSnapshotResult,
)

OUT_DIR_ENV = "ONEX_LINEAR_SNAPSHOT_OUT_DIR"
DEFAULT_OUT_SUBDIR = ".claude_scratch/plans-today"
EXIT_FAILED = 1
EXIT_NO_KEY = 3


def _real_snapshot(out_dir: str) -> ModelLinearSnapshotResult:
    return HandlerLinearSnapshot().handle(ModelLinearSnapshotRequest(out_dir=out_dir))


def _judge(result: ModelLinearSnapshotResult, today: str) -> tuple[bool, str]:
    """Whether the work was done, and the reason when it was not."""
    if result.status not in ("written", "partial"):
        return False, f"node status is {result.status}, not written or partial" + (
            f": {result.reason}" if result.reason else ""
        )
    path = Path(result.path) if result.path else None
    if path is None or path.name != f"linear-{today}.json":
        return False, f"{result.path or 'no path'} is not linear-{today}.json"
    if not path.is_file() or path.stat().st_size == 0:
        return False, f"{path} is missing or empty"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return False, f"{path} is unreadable: {type(error).__name__}"
    issues = document.get("issues") if isinstance(document, dict) else None
    if not isinstance(issues, list) or not issues:
        return False, f"{path} holds no issues list"
    return True, ""


def _record(state_dir: Path, outcome: str, reason: str, issues: int) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "last-run.json").write_text(
        json.dumps({"outcome": outcome, "reason": reason, "issues": issues}) + "\n",
        encoding="utf-8",
    )


def main(
    argv: list[str] | None = None,
    *,
    snapshot: Callable[[str], ModelLinearSnapshotResult] | None = None,
    environ: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> int:
    ap = argparse.ArgumentParser(
        prog="linear_snapshot_tick",
        description="Write today's Linear snapshot and exit non-zero unless the file holds issues.",
    )
    ap.add_argument("--omni-home", dest="registry_root", required=True)
    ap.add_argument("--state-dir", required=True)
    args = ap.parse_args(argv)
    env = os.environ if environ is None else environ
    state_dir = Path(args.state_dir)
    if not env.get(KEY_ENV, "").strip():
        reason = (
            f"{KEY_ENV} is not in the environment (the store reader did not answer)"
        )
        sys.stderr.write(f"linear-snapshot-job | failed reason: {reason}\n")
        _record(state_dir, "failed", reason, 0)
        return EXIT_NO_KEY
    out_dir = env.get(OUT_DIR_ENV) or str(Path(args.registry_root) / DEFAULT_OUT_SUBDIR)
    today = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%d")
    try:
        result = (snapshot or _real_snapshot)(out_dir)
    except (
        Exception
    ) as error:  # the tick must report any failure of the work as its exit
        reason = f"the snapshot raised {type(error).__name__}"
        sys.stderr.write(f"linear-snapshot-job | failed reason: {reason}\n")
        _record(state_dir, "failed", reason, 0)
        return EXIT_FAILED
    done, reason = _judge(result, today)
    if not done:
        sys.stderr.write(f"linear-snapshot-job | failed reason: {reason}\n")
        _record(state_dir, "failed", reason, result.issue_count)
        return EXIT_FAILED
    sys.stdout.write(
        f"linear-snapshot-job | ok issues={result.issue_count} path={result.path} status={result.status}\n"
    )
    _record(state_dir, "ok", "", result.issue_count)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
