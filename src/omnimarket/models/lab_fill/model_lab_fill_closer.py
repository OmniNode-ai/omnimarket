# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab-fill ticket whose work is already built goes to the closer, not to a lane (OMN-23376).

The fill dispatched about 20 fill-ticket lanes every half hour, and most ended skipped-owned, skipped-already-built or done with
no change because the ticket's work was merged and only its Linear boxes were unticked. Each such lane built a worktree and a
virtual environment first. A merged change that names the ticket, or a lane's own already-built report with passing falsifiers,
now routes the ticket to the closer with its evidence, and the fill does not dispatch it again.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")

# The paragraph every lab-fill brief for a ticket carries, so a lane that finds the work already built reports it in the shape the fill reads
# (``BUILT_OUTCOMES`` and the ``falsifiers=`` cell of rules_lab_fill_closer). A passing report is the closer's evidence.
ALREADY_BUILT_LINE = (
    "ALREADY BUILT: if the ticket's work is already on origin, run each acceptance falsifier as the ticket states it, then write your "
    "TERMINAL with outcome=skipped-already-built, the cell falsifiers=pass (every falsifier passed) or falsifiers=fail, and the cell "
    "evidence=<each command you ran and its result>. The fill hands a passing report to the closer and sends no lane for that ticket again."
)


class EnumLabFillCloserReason(StrEnum):
    """Why a ticket goes to the closer instead of a lane."""

    IMPLEMENTATION_MERGED = "implementation-merged"
    ALREADY_BUILT = "already-built"


class ModelLabFillBuiltReport(BaseModel):
    """One lane's own TERMINAL that reported a ticket already built, read from the ledger."""

    model_config = _FROZEN

    ticket: str = Field(pattern=r"^OMN-[0-9]+$")
    lane: str
    reported_at: str
    # The lane ran every acceptance falsifier of the ticket and each passed (the TERMINAL's falsifiers=pass cell).
    falsifiers_passed: bool = False
    evidence: str = ""


class ModelLabFillTerminalRow(BaseModel):
    """One TERMINAL row of the ledger as the send gate reads it: when, what ended it, and the blocker text (OMN-27371)."""

    model_config = _FROZEN

    ticket: str = Field(pattern=r"^OMN-[0-9]+$")
    lane: str
    at: str
    outcome: str
    blocker: str = ""


class ModelLabFillCloserRoute(BaseModel):
    """A ticket the fill hands to the closer, with the evidence it holds; the closer closes on evidence, never on a merge alone."""

    model_config = _FROZEN

    ticket: str
    reason: EnumLabFillCloserReason
    # The merged pull requests (repo#number, or repo@sha for a merge with no number) that name the ticket.
    prs: tuple[str, ...] = ()
    # The lane that reported the ticket already built, and what it ran.
    lane: str = ""
    evidence: str = ""
    closer: str
