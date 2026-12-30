# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host timer's Linear snapshot tick: it exits by the work it did, never by the node's status alone.

``python -m omnimarket.nodes.node_linear_snapshot_effect.runtime_linear_snapshot_tick --omni-home H --state-dir S``
runs the snapshot node and returns 0 only when today's ``linear-<UTC date>.json`` exists, is non-empty and holds a
non-empty ``issues`` list. A ``stale`` or ``failed`` node status, a missing file, a file of another date and an empty list
all return 1, and so does a run the node could not authorise (no key). The key reaches the node from the host store reader
the unit starts through, which starts the tick only when the key answers; the tick reads no setting and never prints one.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from .handlers.handler_linear_snapshot import HandlerLinearSnapshot
from .models.model_linear_snapshot import (
    ModelLinearSnapshotRequest,
    ModelLinearSnapshotResult,
)

DEFAULT_OUT_SUBDIR = ".claude_scratch/plans-today"
EXIT_FAILED = 1


def _snapshot_with(
    handler: HandlerLinearSnapshot,
) -> Callable[[str], ModelLinearSnapshotResult]:
    """The snapshot call that runs the handler it is given."""

    def run(out_dir: str) -> ModelLinearSnapshotResult:
        return handler.handle(ModelLinearSnapshotRequest(out_dir=out_dir))

    return run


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
    now: datetime | None = None,
) -> int:
    ap = argparse.ArgumentParser(
        prog="linear_snapshot_tick",
        description="Write today's Linear snapshot and exit non-zero unless the file holds issues.",
    )
    ap.add_argument("--omni-home", dest="registry_root", required=True)
    ap.add_argument("--state-dir", required=True)
    ap.add_argument(
        "--out-dir",
        help="the directory the snapshot is written into (default: the registry root's plans-today directory)",
    )
    args = ap.parse_args(argv)
    state_dir = Path(args.state_dir)
    out_dir = args.out_dir or str(Path(args.registry_root) / DEFAULT_OUT_SUBDIR)
    today = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%d")
    try:
        if snapshot is None:
            raise RuntimeError("no snapshot handler was supplied")
        result = snapshot(out_dir)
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
    raise SystemExit(main(snapshot=_snapshot_with(HandlerLinearSnapshot())))
