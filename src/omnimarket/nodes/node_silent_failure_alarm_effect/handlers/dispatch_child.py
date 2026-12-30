# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The detached assemble-check-dispatch child of one job-exit episode (OMN-23280).

The alarm's tick writes the episode's body and a spec file, and starts this module detached; the tick no longer waits
on ``lane_brief.py check``, which queues for a check slot for up to 900 s under load. The child assembles the brief,
checks it and, on a ``REFUSED stale`` refusal (the ledger moved between the section 3a read and the check on a ticket
that many rows touch), assembles again, a bounded number of times inside a bounded time. It then starts the remote-lane
runner and appends its own STATUS row, ``dispatched=yes`` or ``dispatched=no`` with the reason.

    python -m omnimarket.nodes.node_silent_failure_alarm_effect.handlers.dispatch_child <spec.json>
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..protocols import ProtocolAlarmLedger
from .alarm_io import BusAlarmLedger
from .job_exit_brief import CHECK_QUEUE_WAIT_S, prepare_job_brief

MAX_ATTEMPTS = 3
# No new assembly starts after the check's own queue wait has passed since the child began.
RETRY_WINDOW_S = CHECK_QUEUE_WAIT_S
# The refusal text the typed reason carries after ``REFUSED``: "stale: ...".
STALE = re.compile(r"\bstale\b")
# A runner that exits nonzero this soon after its start did not start a lane.
RUNNER_SETTLE_S = 3


def _status(spec: Mapping[str, Any], dispatched: bool, text: str) -> str:
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f"{stamp} | STATUS | lane=silent-failure-alarm | ticket={spec['ticket']} | "
        f"actor=launchd:silent-failure-alarm | episode={spec['episode']} | job={spec['label']} | "
        f"cause={spec['cause']} | lane_kind={spec['lane_kind']} | "
        f"dispatched={'yes' if dispatched else 'no'} | {text}"
    )


def _assemble(spec: Mapping[str, Any]) -> tuple[str | None, int]:
    """Assemble and check the brief, again on a stale refusal; (refusal or None, attempts made)."""
    began = time.monotonic()
    refusal: str | None = None
    attempts = 0
    while attempts < MAX_ATTEMPTS:
        attempts += 1
        refusal = prepare_job_brief(
            spec["body"],
            lane=spec["lane"],
            ticket=spec["ticket"],
            model=spec["model"],
            brief_path=Path(spec["brief"]),
            root=Path(spec["root"]) if spec.get("root") else None,
            ledger_rows=lambda _hours: spec["ledger_window"],
            ledger_range=lambda _since, _until, _kind: spec["ledger_ruling"],
        )
        if refusal is None or STALE.search(refusal) is None:
            break
        if time.monotonic() - began >= RETRY_WINDOW_S:
            break
    return refusal, attempts


def _start_runner(spec: Mapping[str, Any]) -> str | None:
    """Start the runner detached; None when it is running or exited 0, else why it did not start."""
    with Path(spec["log"]).open("ab") as output:
        try:
            runner = subprocess.Popen(
                [
                    *spec["dispatch_command"],
                    "--brief",
                    spec["brief"],
                    "--lane",
                    spec["lane"],
                    "--model",
                    spec["model"],
                    "--ticket",
                    spec["ticket"],
                ],
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
            )
        except OSError as exc:
            return f"runner did not start: {' '.join(str(exc).split())[:300]}"
    try:
        code = runner.wait(timeout=RUNNER_SETTLE_S)
    except subprocess.TimeoutExpired:
        return None
    if code == 0:
        return None
    tail = " ".join(Path(spec["log"]).read_text(errors="replace").split())[-300:]
    return f"runner exited {code}: {tail}"


def run(spec: Mapping[str, Any], ledger: ProtocolAlarmLedger) -> bool:
    """Assemble, check, start the lane and append the STATUS row; True when the lane started."""
    refusal, attempts = _assemble(spec)
    why = refusal
    if why is None:
        why = _start_runner(spec)
    if why is None:
        row = _status(
            spec,
            True,
            f"fix lane dispatched through the remote-lane runner for {spec['label']} "
            f"(assembly attempts={attempts})",
        )
    else:
        row = _status(
            spec,
            False,
            f"fix lane not dispatched for {spec['label']}: {why} (assembly attempts={attempts})",
        )
    appended, detail = ledger.append(row)
    if not appended:
        sys.stderr.write(f"dispatch_child: STATUS append failed: {detail}\n")
    return why is None


def main(argv: list[str]) -> int:
    spec = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    return 0 if run(spec, BusAlarmLedger()) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
