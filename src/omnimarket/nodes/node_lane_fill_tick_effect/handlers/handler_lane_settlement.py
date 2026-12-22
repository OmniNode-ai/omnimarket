# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which lanes run and which ended with no ending row (OMN-26673). Pure: the hosts and the ledger were read before."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    ModelOpenClaim,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_lane_settlement import (
    ModelLaneEnding,
    ModelLaneSettlement,
    ModelLaneSettlementRequest,
    ModelRunEvidence,
)

DIED = "died"
_NOTE_CHARS = 400


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cell(text: str) -> str:
    return " ".join(text.replace("|", "/").split())[:_NOTE_CHARS]


def _why_died(evidence: ModelRunEvidence) -> str:
    if not evidence.started:
        return "the engine never started on the host after the CLAIM"
    cause = (
        f"ended by {evidence.signal}"
        if evidence.signal
        else f"ended with exit code {evidence.exit_code}"
        if evidence.exit_code is not None
        else "its processes are gone with no exit code"
    )
    return f"the engine stated no result and {cause}"


def _ending(
    claim: ModelOpenClaim, evidence: ModelRunEvidence, now: datetime
) -> ModelLaneEnding:
    """The row: the lane's own outcome when it stated one, else ``died`` with the cause and where its work is."""
    outcome = evidence.outcome or DIED
    cells = [
        _stamp(now),
        "TERMINAL",
        f"lane={claim.lane}",
        f"ticket={claim.ticket}",
        "actor=script:lane-queue-fill",
        "model=none",
        "friction=none",
        f"closes-CLAIM={_stamp(claim.at)}",
        f"outcome={outcome}",
        f"host={claim.host}",
        f"run={claim.run}",
    ]
    if evidence.delegation:
        cells.append(_cell(evidence.delegation))
    if evidence.pr:
        cells.append(f"pr={evidence.pr}")
    if outcome == DIED:
        cells.append(f"blocker={_why_died(evidence)}")
    elif evidence.note:
        cells.append(f"blocker={_cell(evidence.note)}")
    if evidence.branch:
        cells.append(f"branch={evidence.branch}")
    if evidence.worktree:
        held = (
            "its-branch-is-on-origin"
            if evidence.pushed or evidence.pr
            else "no-pushed-head-seen-on-the-host"
        )
        cells.append(f"worktree=kept:{evidence.worktree}:{held}")
    ended = f" at {_stamp(evidence.ended_at)}" if evidence.ended_at is not None else ""
    cells.append(
        f"The lane ended{ended} and its runner wrote no TERMINAL; this ending was read from the host"
    )
    return ModelLaneEnding(
        lane=claim.lane, run=claim.run, outcome=outcome, row=" | ".join(cells)
    )


class HandlerLaneSettlement:
    """The running count from the hosts' processes, and one ending per claimed run that has none."""

    def handle(self, request: ModelLaneSettlementRequest) -> ModelLaneSettlement:
        unread = {h.host for h in request.hosts if h.unread}
        read = {h.host for h in request.hosts} - unread
        live = {run for h in request.hosts for run in h.live}
        evidence = {(h.host, e.run): e for h in request.hosts for e in h.evidence}
        by_run = {claim.run: claim for claim in request.claims}
        running = {by_run[r].lane if r in by_run else r for r in live}
        endings: list[ModelLaneEnding] = []
        start_grace = timedelta(seconds=request.bounds.start_grace_s)
        end_grace = timedelta(seconds=request.bounds.end_grace_s)
        for claim in request.claims:
            if claim.run in live:
                continue
            if request.now - claim.at < start_grace or claim.host not in read:
                # Still starting, or on a host nobody read: its room stays held and nothing is said of it.
                running.add(claim.lane)
                continue
            found = evidence.get((claim.host, claim.run))
            # A host that did not answer may hold the lane's live runner, which writes the ending itself.
            if found is None or unread:
                continue
            ended = found.ended_at or claim.at
            if request.now - ended < end_grace:
                continue
            endings.append(_ending(claim, found, request.now))
        return ModelLaneSettlement(
            live=len(live),
            running=frozenset(running),
            unread=tuple(sorted(unread)),
            endings=tuple(endings),
        )


__all__ = ["DIED", "HandlerLaneSettlement"]
