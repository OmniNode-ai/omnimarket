# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerWorkflowLaneOrphanClaim: close the CLAIM of a workflow lane that died on a login lapse (OMN-19998).

``handle(request: ModelWorkflowLaneOrphanClaimRequest) -> ModelWorkflowLaneOrphanClaimResult``.

A lane whose next call got the harness's ``authentication_failed`` frame ends in state ``error``
and cannot write its own TERMINAL, so its CLAIM stays open and the lane-result sweep, which reads
only TERMINAL receipts, never sees it. For each such agent whose lane has an open CLAIM this
returns one TERMINAL row (outcome=failed, cause=auth-lapse, closes-CLAIM=<claim time>) and one
requeue request naming the lane. Any other error, a closed claim and a completed agent yield
nothing. Pure: the same facts give the same rows.
"""

from __future__ import annotations

from omnimarket.models.workflow_lane_orphan_claim.model_workflow_lane_orphan_claim import (
    ModelLaneRequeue,
    ModelWorkflowLaneOrphanClaimRequest,
    ModelWorkflowLaneOrphanClaimResult,
)

__all__: list[str] = ["HandlerWorkflowLaneOrphanClaim"]

ERROR_STATE = "error"
AUTH_ERROR = "authentication_failed"


def _cell(value: str) -> str:
    """Free text must never create extra ledger cells or rows."""
    return " ".join(value.replace("|", "/").split())


def _open_lanes(ledger_lines: tuple[str, ...]) -> frozenset[str]:
    """Lanes whose latest CLAIM or TERMINAL row is a CLAIM."""
    state: dict[str, bool] = {}
    for line in ledger_lines:
        cells = [c.strip() for c in line.split("|")]
        if len(cells) < 2 or cells[1] not in ("CLAIM", "TERMINAL"):
            continue
        for cell in cells:
            if cell.startswith("lane="):
                state[cell.removeprefix("lane=")] = cells[1] == "CLAIM"
                break
    return frozenset(lane for lane, is_open in state.items() if is_open)


class HandlerWorkflowLaneOrphanClaim:
    """Terminalize and requeue the lanes an authentication lapse left with an open CLAIM."""

    def handle(
        self, request: ModelWorkflowLaneOrphanClaimRequest
    ) -> ModelWorkflowLaneOrphanClaimResult:
        open_lanes = _open_lanes(request.ledger_lines)
        rows: list[str] = []
        requeues: list[ModelLaneRequeue] = []
        seen: set[str] = set()
        for agent in request.agents:
            if agent.state != ERROR_STATE or agent.error != AUTH_ERROR:
                continue
            if agent.lane not in open_lanes or agent.lane in seen:
                continue
            seen.add(agent.lane)
            reason = _cell(
                f"the harness ended agent {agent.label} with error={agent.error} "
                f"({agent.error_text}); the lane could not write its TERMINAL"
            )
            rows.append(
                f"{request.stamp} | TERMINAL | lane={agent.lane} | outcome=failed | "
                f"cause=auth-lapse | closes-CLAIM={agent.claim_time} | worktree=none | "
                f"friction=none | {reason}"
            )
            requeues.append(
                ModelLaneRequeue(lane=agent.lane, claim_time=agent.claim_time)
            )
        return ModelWorkflowLaneOrphanClaimResult(
            terminal_rows=tuple(rows), requeues=tuple(requeues)
        )
