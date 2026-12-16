# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerCloserOrphanClaim: close the CLAIM of a dod-closeout-sweep run the driver ended (OMN-20655).

``handle(request: ModelCloserOrphanClaimRequest) -> ModelCloserOrphanClaimResult``.

A closer run the harness ended (timeout, abandoned_background, failed) never reached the
workflow's own catch, so its CLAIM stayed open and the next run read it as a peer's for the whole
110 minute window. This is the judgement of ``terminalize_orphan_claim`` of
``morning_workflows_tick.sh`` (the frozen repository), with the FRICTION and TERMINAL rows of
``failure_rows`` of its closeout-completion handler (OMN-20718): the TERMINAL names the run in
``failed_run=``, not ``run=``, because a run that threw is neither delivered nor a completed run
to the zero-flip streak. Pure: the same facts give the same rows.
"""

from __future__ import annotations

import re

from omnimarket.models.closer_orphan_claim.model_closer_orphan_claim import (
    ModelCloserOrphanClaimRequest,
    ModelCloserOrphanClaimResult,
)

__all__: list[str] = ["HandlerCloserOrphanClaim"]

LANE = "dod-closeout-sweep"
WORKFLOW = "dod-closeout-sweep"
KILLED_PHASES = frozenset({"timeout", "abandoned_background", "failed"})
_FIRE_ID = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})\d{2}Z-")


def _cell(value: str) -> str:
    """Free text must never create extra ledger cells or rows."""
    return " ".join(value.replace("|", "/").split())


def _claim_is_open(ledger_lines: tuple[str, ...], run_key: str) -> bool:
    claimed = False
    for line in ledger_lines:
        cells = [c.strip() for c in line.split("|")]
        if f"lane={LANE}" not in cells or len(cells) < 2:
            continue
        if cells[1] == "CLAIM":
            claimed = f"run={run_key}" in cells
        elif cells[1] == "TERMINAL":
            claimed = False
    return claimed


class HandlerCloserOrphanClaim:
    """Decide whether a killed closer run left its CLAIM open, and write the rows that close it."""

    def handle(
        self, request: ModelCloserOrphanClaimRequest
    ) -> ModelCloserOrphanClaimResult:
        if request.workflow != WORKFLOW or request.phase not in KILLED_PHASES:
            return ModelCloserOrphanClaimResult(state="not_applicable")
        match = _FIRE_ID.match(request.fire_id)
        if match is None:
            return ModelCloserOrphanClaimResult(state="no_run_key")
        year, month, day, hour, minute = match.groups()
        run_key = f"{year}-{month}-{day}T{hour}{minute}Z"
        if not _claim_is_open(request.ledger_lines, run_key):
            return ModelCloserOrphanClaimResult(state="no_open_claim", run_key=run_key)
        reason = _cell(
            f"the driver ended the run: phase={request.phase} exit={request.exit_code} "
            f"after {request.duration_s}s; the workflow catch never ran "
            f"(run log {request.run_log})"
        )
        stamp = request.stamp
        common = f"lane={LANE} | actor=launchd:{LANE}"
        rows = (
            f"{stamp} | FRICTION | {common} | run={run_key} | existing=OMN-20718 | "
            "class=run-threw | cost=est ~1.5 lane-hours (this run's declared scheduled "
            f"closer budget, lost) | {reason}\n"
            f"{stamp} | TERMINAL | {common} | failed_run={run_key} | ticket=OMN-17427 | "
            f"worktree=none | outcome=failed | friction={stamp} lane={LANE} | {reason}\n"
        )
        return ModelCloserOrphanClaimResult(
            state="terminalize", run_key=run_key, rows=rows
        )
