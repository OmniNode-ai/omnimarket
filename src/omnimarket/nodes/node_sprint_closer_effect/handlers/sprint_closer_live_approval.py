# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a live run may write for a ticket (OMN-28496).

A live run writes only for a ticket the stored approval names. The decision is one pure function; the reader reads the
record again for every write, strictly (``sprint_closer_strict_approval``), so a withdrawn approval stops the next write.
"""

from __future__ import annotations

from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_strict_approval import (
    DECISION_POINT,
    SETTING_ID,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumLiveWriteRefusal,
    ModelLiveWriteDecision,
    ModelLiveWriteRequest,
)


class LiveWriteRefusedError(RuntimeError):
    """A live write was not sent; ``decision`` says why."""

    def __init__(self, decision: ModelLiveWriteDecision) -> None:
        super().__init__(decision.detail)
        self.decision = decision


def decide_live_write(request: ModelLiveWriteRequest) -> ModelLiveWriteDecision:
    if request.dry_run:
        return ModelLiveWriteDecision(write=False, refusal=None, detail="")
    if request.approval is None or request.approval.unread_reason is not None:
        reason = (
            request.approval.unread_reason if request.approval is not None else None
        )
        detail = f"{request.ticket_id}: approval {SETTING_ID} unread"
        if reason:
            detail = f"{detail}: {reason}"
        return ModelLiveWriteDecision(
            write=False, refusal=EnumLiveWriteRefusal.APPROVAL_UNREAD, detail=detail
        )
    approval = request.approval
    if approval.approved_ticket_ids is None:
        return ModelLiveWriteDecision(
            write=False,
            refusal=EnumLiveWriteRefusal.NO_APPROVAL,
            detail=(
                f"{request.ticket_id}: no approval record in {SETTING_ID}. Before one is stored: {DECISION_POINT}."
            ),
        )
    if not approval.approved_ticket_ids:
        return ModelLiveWriteDecision(
            write=False,
            refusal=EnumLiveWriteRefusal.APPROVAL_EMPTY,
            detail=f"{request.ticket_id}: approval {SETTING_ID} names no tickets",
        )
    if request.ticket_id in approval.approved_ticket_ids:
        return ModelLiveWriteDecision(write=True, refusal=None, detail="")
    number = request.ticket_id.rsplit("-", 1)[-1]
    if number and any(number in entry for entry in approval.approved_ticket_ids):
        return ModelLiveWriteDecision(
            write=False,
            refusal=EnumLiveWriteRefusal.NUMBER_ONLY_IN_TEXT,
            detail=f"{request.ticket_id}: approval {SETTING_ID} contains only the number {number}",
        )
    return ModelLiveWriteDecision(
        write=False,
        refusal=EnumLiveWriteRefusal.ANOTHER_TICKET,
        detail=f"{request.ticket_id}: approval {SETTING_ID} names another ticket",
    )
