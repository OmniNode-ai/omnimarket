# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The readings the tick could not take, sent for a decision and queued for one repair worker (OMN-20867).

The request goes over the bus on the hourly tick decision compute's command topic, as that node's contract declares
it, through the same contract driven runtime the tick's own ingress uses. The repair line it answers is loaded into
the lane queue by the queue's own ``queue-load`` verb, which runs the queue's intake, so a placer can take it.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml
from omnibase_core.enums.enum_workflow_result import EnumWorkflowResult
from omnibase_core.runtime.runtime_local import RuntimeLocal
from pydantic import BaseModel

from omnimarket.models.queue_backfill import ModelQueueLine
from omnimarket.nodes.node_hourly_tick_effect.models.model_hourly_tick import (
    ModelTickUnreadRequest,
    ModelTickUnreadResult,
)

PACKAGE = "omnimarket.nodes.node_hourly_tick_effect"
PENDING_MODULE = (
    "omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_work_queue"
)
QUEUE_MODULE = "omnimarket.nodes.node_lab_fill_temporal_effect"
#: ``queue-load``'s exit for a line its intake refused.
EXIT_REFUSED = 65


def _contract(package: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(
        files(package).joinpath("contract.yaml").read_text(encoding="utf-8")
    )
    return loaded


def run_command(
    argv: list[str], stdin: str, timeout_s: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )


def send_request(
    contract: Path, payload: dict[str, Any], state_root: Path, timeout_s: int
) -> dict[str, Any]:
    """Publish ``payload`` on the node's command topic and return the handler's answer."""
    state_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hourly-tick-unread-") as scratch:
        input_path = Path(scratch) / "request.json"
        input_path.write_text(json.dumps(payload))
        runtime = RuntimeLocal(
            workflow_path=contract,
            state_root=state_root,
            input_path=input_path,
            timeout=timeout_s,
        )
        outcome = runtime.run()
    answer = runtime.handler_result
    if outcome is not EnumWorkflowResult.COMPLETED or not isinstance(answer, BaseModel):
        raise RuntimeError(
            f"hourly-tick: the unread request was not answered: {outcome.value}; {runtime.last_error}"
        )
    return answer.model_dump(mode="json", by_alias=True)


def pending_lanes(timeout_s: float) -> tuple[str, ...]:
    """The lanes waiting in the lane queue; an unreadable queue raises."""
    done = run_command([sys.executable, "-m", PENDING_MODULE, "pending"], "", timeout_s)
    if done.returncode != 0:
        raise RuntimeError(
            f"hourly-tick: the lane queue did not answer (exit {done.returncode}): {done.stderr.strip()[-400:]}"
        )
    return tuple(
        str(item) for item in json.loads(done.stdout.splitlines()[-1])["items"]
    )


def open_claim_lanes(rows: tuple[str, ...]) -> tuple[str, ...]:
    """The lanes whose newest CLAIM or TERMINAL row in ``rows`` is a CLAIM."""
    newest: dict[str, tuple[str, str]] = {}
    for row in rows:
        cells = [cell.strip() for cell in row.split("|")]
        if len(cells) < 3 or cells[1] not in {"CLAIM", "TERMINAL"}:
            continue
        for cell in cells[2:]:
            if cell.startswith("lane="):
                lane = cell.removeprefix("lane=")
                if cells[0] >= newest.get(lane, ("", ""))[0]:
                    newest[lane] = (cells[0], cells[1])
                break
    return tuple(sorted(lane for lane, (_, kind) in newest.items() if kind == "CLAIM"))


def load_line(line: ModelQueueLine, root: Path, timeout_s: float) -> str:
    """Load one line with ``queue-load``; the intake's refusal, or empty when the queue stored it."""
    done = run_command(
        [
            sys.executable,
            "-m",
            QUEUE_MODULE,
            "queue-load",
            "--registry-root",
            str(root),
            "--file",
            "-",
        ],
        f"{line.tsv}\n",
        timeout_s,
    )
    printed = done.stdout.strip().splitlines()
    stored = done.returncode == 0 and printed
    if stored and line.lane in json.loads(printed[-1])["stored_names"]:
        return ""
    detail = f"{done.stdout.strip()[-600:]} {done.stderr.strip()[-600:]}".strip()
    if done.returncode == EXIT_REFUSED:
        return detail
    raise RuntimeError(
        f"hourly-tick: queue-load did not store {line.lane} (exit {done.returncode}): {detail}"
    )


def queue_unread_readings(request: ModelTickUnreadRequest) -> ModelTickUnreadResult:
    """One unread request sent, at most one repair line loaded."""
    declared = _contract(PACKAGE)["unread_repair"]
    package = str(declared["decision_package"])
    timeout_s = int(declared["command_timeout_seconds"])
    settings = _contract(package)["config"]["hourly_tick_decision"]["unread_repair"]
    open_lanes = (
        *pending_lanes(timeout_s),
        *open_claim_lanes(request.ledger_rows),
    )
    answer = send_request(
        Path(str(files(package).joinpath("contract.yaml"))),
        {
            "kind": "unread",
            "now": request.now,
            "unreadReadings": [r.model_dump() for r in request.readings],
            "openLanes": list(open_lanes),
            "unreadRepair": settings,
        },
        request.state_root,
        timeout_s,
    )
    if answer.get("repair_line") is None:
        return ModelTickUnreadResult(outcome="already-open")
    line = ModelQueueLine.model_validate(answer["repair_line"])
    if refusal := load_line(line, request.registry_root, timeout_s):
        return ModelTickUnreadResult(outcome="refused", lane=line.lane, refusal=refusal)
    return ModelTickUnreadResult(outcome="stored", lane=line.lane)
