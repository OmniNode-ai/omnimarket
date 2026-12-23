# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The commit a host runs its landing decision from, against the merged changes of what it pins (OMN-28075).

The landing controller runs the decision node and the red-triage node from a commit pin that only a pull request moves. The conflict
brief repair (#8587) merged on 2026-12-23 and the controller went on running a pin from 2026-11-20, eleven merged changes back, with
no reading that said so. Any merged change of a pinned node that the pinned commit does not hold raises.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from omnimarket.models.silent_failure_alarm.model_decision_pin_alarm import (
    ModelDecisionPinResult,
)
from omnimarket.models.silent_failure_alarm.ticket_cell import ticket_cell

from ..models.model_silent_failure_alarm_options import ModelDecisionPinDeclaration
from .alarm_io import one_line

DECISION_PIN = "decision-pin"
_LANE = "silent-failure-alarm"
_COMMIT = re.compile(r"[0-9a-f]{40}")
_PULL_REQUEST = re.compile(r"\((#\d+)\)\s*$")
_LISTED = 12
_FIX = "move the pin to the merged commit in a pull request that carries the model check receipt of that commit"


def read_missing_changes(
    pin_file: Path | None, registry_root: Path, timeout_seconds: int
) -> tuple[tuple[str, ...] | None, str]:
    """The merged changes the installed pin lacks, newest first, or why they could not be read. No pin file reads nothing."""
    if pin_file is None:
        return None, ""
    try:
        declared = ModelDecisionPinDeclaration.packaged()
        pin = json.loads(pin_file.read_text(encoding="utf-8"))
        commit, node, repo = pin["commit"], pin["node"], pin["repo"]
        if not _COMMIT.fullmatch(commit):
            return None, "the pin names no full commit"
        done = subprocess.run(
            [
                "git",
                "-C",
                str(registry_root / repo.rpartition("/")[2]),
                "log",
                "--format=%h %s",
                f"{commit}..{declared.ref}",
                "--",
                node,
                *declared.also_pinned,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_seconds,
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return None, one_line(exc, "the pin could not be read")
    except subprocess.TimeoutExpired as exc:
        return None, one_line(exc, "the history read timed out")
    if done.returncode != 0:
        return None, one_line(done.stderr, f"exit {done.returncode}")
    return tuple(line for line in done.stdout.splitlines() if line), ""


def decide_decision_pin(
    host: str, missing: tuple[str, ...] | None, ticket: str | None
) -> ModelDecisionPinResult:
    """CURRENT, BEHIND or UNKNOWN; only BEHIND raises."""
    if missing is None:
        return ModelDecisionPinResult(alarm=False, state="UNKNOWN")
    if not missing:
        return ModelDecisionPinResult(alarm=False, state="CURRENT")
    names = [
        found[1] if (found := _PULL_REQUEST.search(line)) else line.split()[0]
        for line in missing
    ]
    listed = ", ".join(names[:_LISTED])
    if len(names) > _LISTED:
        listed += f" and {len(names) - _LISTED} more"
    finding = f"{host}: the landing decision pin lacks {len(names)} merged change(s) of the nodes it runs: {listed}"
    cells = (
        f"FRICTION | lane={_LANE} | {ticket_cell(ticket)} | actor=launchd:{_LANE} | "
        f"class={DECISION_PIN} | changes={len(names)} | "
        f"cost=est ~60 minutes of landing decisions made without those changes | {finding}; fix: {_FIX}"
    )
    return ModelDecisionPinResult(
        alarm=True,
        state="BEHIND",
        friction_cells=cells,
        alert_text=f"DECISION PIN {finding}; fix: {_FIX}",
    )
