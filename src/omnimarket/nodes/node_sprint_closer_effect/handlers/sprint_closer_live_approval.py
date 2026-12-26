# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a live run may write for a ticket (OMN-28496).

A live run writes only for a ticket the stored approval names. The decision is one pure function; the reader reads the
record again for every write, from the settings store only, so a withdrawn approval stops the next write.
"""

from __future__ import annotations

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumLiveWriteRefusal,
    ModelLiveApprovalReading,
    ModelLiveWriteDecision,
    ModelLiveWriteRequest,
    ModelSprintCloserLiveApproval,
)

SETTING_ID = "sprint_closer_live_approval"


class LiveWriteRefusedError(RuntimeError):
    """A live write was not sent; ``decision`` says why."""

    def __init__(self, decision: ModelLiveWriteDecision) -> None:
        super().__init__(decision.detail)
        self.decision = decision


def read_live_write_approval() -> ModelLiveApprovalReading:
    """One read of the stored approval, from the settings store only: a host's copy could hold a withdrawn one."""
    try:
        store = customer_path_settings.declared_store_from_inputs(SETTING_ID)
        if store is None:
            return ModelLiveApprovalReading(
                unread_reason="no settings store is declared"
            )
        record = customer_path_settings.load_store_setting(
            SETTING_ID, ModelSprintCloserLiveApproval, store=store
        )
    except NodeOverlayNotFoundError:
        return ModelLiveApprovalReading()
    except Exception as exc:  # anything else is one fact: the approval was not read
        return ModelLiveApprovalReading(
            unread_reason=f"{type(exc).__name__}: {exc}"[:300]
        )
    return ModelLiveApprovalReading(approved_ticket_ids=record.approved_ticket_ids)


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
            detail=f"{request.ticket_id}: no approval record in {SETTING_ID}",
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
