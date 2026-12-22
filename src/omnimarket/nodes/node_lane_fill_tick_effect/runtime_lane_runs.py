# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask every lab host for its live lane runs and write the ending of each run that has none (OMN-26673)."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from pydantic import ValidationError

from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LaneQueueInputError,
    ModelLaneRows,
    ledger_appender,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_lane_settlement import (
    HandlerLaneSettlement,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_lane_settlement import (
    ModelHostRuns,
    ModelLaneEnding,
    ModelLaneHost,
    ModelLaneHosts,
    ModelLaneRunsSettings,
    ModelLaneSettlement,
    ModelLaneSettlementBounds,
    ModelLaneSettlementRequest,
    ModelRunEvidence,
)

PROGRAM = Path(__file__).with_name("lane_run_evidence.py")
SSH_CONNECT_FAILED = 255
Run = Callable[[Sequence[str], str, int], "subprocess.CompletedProcess[str]"]


def _run(argv: Sequence[str], text: str, timeout: int) -> Any:
    return subprocess.run(
        list(argv),
        input=text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def read_host(
    row: ModelLaneHost,
    request: Mapping[str, Any],
    bounds: ModelLaneSettlementBounds,
    run: Run = _run,
) -> ModelHostRuns:
    """One host's answer; its next declared destination is tried only when ssh itself could not connect."""
    remote = f"python3 - {shlex.quote(json.dumps(request))}"
    why = ""
    for target in row.targets:
        argv = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            f"ConnectTimeout={bounds.connect_timeout_s}",
            target,
            remote,
        ]
        try:
            done = run(argv, PROGRAM.read_text("utf-8"), bounds.read_timeout_s)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return ModelHostRuns(host=row.name, unread=type(exc).__name__)
        if done.returncode == 0:
            try:
                answer = json.loads(done.stdout)
                return ModelHostRuns(
                    host=row.name,
                    live=tuple(answer["live"]),
                    evidence=tuple(
                        ModelRunEvidence.model_validate(e) for e in answer["evidence"]
                    ),
                )
            except (ValueError, KeyError, TypeError, ValidationError) as exc:
                return ModelHostRuns(host=row.name, unread=type(exc).__name__)
        said = (done.stderr.strip().splitlines() or ["no output"])[-1]
        why = f"exit {done.returncode}: {said[:160]}"
        if done.returncode != SSH_CONNECT_FAILED:
            break
    return ModelHostRuns(host=row.name, unread=why)


def lane_settler(
    config: Mapping[str, Any],
    settings: object,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    *,
    read_hosts: Callable[[], ModelLaneHosts],
    handler: HandlerLaneSettlement,
    dry_run: bool = False,
    run: Run = _run,
    append: Callable[[str, str], str] | None = None,
) -> Callable[[ModelLaneRows], ModelLaneSettlement]:
    """Reads the lab hosts at once, decides, and appends each ending (none on a dry run).

    ``settings`` is the contract's ``lane_runs`` block. A row the ledger refuses is named on stderr and tried again by the
    next pass; the run id is the append's request id, so a row is on the ledger once however many passes send it.
    """
    declared = ModelLaneRunsSettings.model_validate(settings)
    bounds = declared.bounds

    def settle(lanes: ModelLaneRows, /) -> ModelLaneSettlement:
        lab = read_hosts()
        rows = lab.hosts

        def ask(row: ModelLaneHost) -> ModelHostRuns:
            request = {
                "runs": [c.run for c in lanes.open_claims if c.host == row.name],
                "runs_dir": declared.runs_dir,
                "transcripts_dir": declared.transcripts_dir,
                "roots": list(lab.roots),
                "git_timeout_s": bounds.git_timeout_s,
            }
            return read_host(row, request, bounds, run)

        with ThreadPoolExecutor(max(1, len(rows))) as pool:
            answers = tuple(pool.map(ask, rows))
        for answer in answers:
            if answer.unread:
                sys.stderr.write(f"lane-runs UNREAD {answer.host}: {answer.unread}\n")
        if rows and all(a.unread for a in answers):
            raise LaneQueueInputError("lane-runs: no lab host answered")
        settled = handler.handle(
            ModelLaneSettlementRequest(
                claims=lanes.open_claims, hosts=answers, now=now(), bounds=bounds
            )
        )
        if dry_run:
            return settled
        write = append or ledger_appender(config, env)

        def send(ending: ModelLaneEnding) -> None:
            refused = write(ending.row, str(uuid5(NAMESPACE_URL, f"onex:{ending.run}")))
            if refused:
                sys.stderr.write(f"lane-runs ENDING-LOST {ending.lane}: {refused}\n")

        with ThreadPoolExecutor(bounds.max_parallel_writes) as pool:
            list(pool.map(send, settled.endings))
        return settled

    return settle


__all__ = ["lane_settler", "read_host"]
