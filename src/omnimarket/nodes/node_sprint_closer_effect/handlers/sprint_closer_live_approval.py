# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a live run may write for a ticket (OMN-28496), and how the closer reads a stored record (OMN-28333).

A live run writes only for a ticket the stored approval names. The decision is one pure function; the reader reads the
record again for every write, strictly (``sprint_closer_strict_approval``), so a withdrawn approval stops the next write.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import resources
from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel

from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_fresh_snapshot_overlay,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_strict_approval import (
    CLAIM_POINT,
    DECISION_POINT,
    SETTING_ID,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumApprovalEntryState,
    EnumLiveWriteRefusal,
    ModelCloseClaim,
    ModelLiveApprovalReading,
    ModelLiveWriteDecision,
    ModelLiveWriteRequest,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore


class LiveWriteRefusedError(RuntimeError):
    """A live write was not sent; ``decision`` says why."""

    def __init__(self, decision: ModelLiveWriteDecision) -> None:
        super().__init__(decision.detail)
        self.decision = decision


def store_snapshot_root() -> str:
    """The folder of the host's store copies, as this node's contract declares it."""
    text = (
        resources.files("omnimarket.nodes.node_sprint_closer_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return str(yaml.safe_load(text)["sprint_closer"]["store_snapshot_root"])


def read_stored[ModelT: BaseModel](
    overlay_id: str,
    model: type[ModelT],
    from_store: Callable[..., ModelT],
    store: ProtocolOverlayStore | None = None,
    *,
    now: datetime | None = None,
    environ: Mapping[str, str] | None = None,
) -> ModelT | None:
    """One stored record of the closer, or None when it cannot be read.

    The store handed in, else the one the process declares, is the only source when there is one: a store that does
    not answer or holds no record is unread. With no store, the host's copy, refreshed within its keep-list bound.
    ``from_store`` is the caller's ``load_store_setting``, bound to the record it reads, so each record's name stands
    at its reader.
    """
    try:
        chosen = store
        if chosen is None:
            chosen = declared_store_from_inputs(overlay_id, environ)
        if chosen is not None:
            return from_store(store=chosen)
        return read_fresh_snapshot_overlay(
            overlay_id,
            model,
            store_snapshot_root(),
            now=datetime.now(UTC) if now is None else now,
        )
    except (NodeOverlayError, StoreSnapshotUnusableError):
        return None


def claim_hold_refusal(
    approval: ModelLiveApprovalReading,
    claim: ModelCloseClaim,
    ticket_id: str,
    now: datetime,
) -> tuple[EnumLiveWriteRefusal, str] | None:
    """Why ``claim`` does not let this ticket's request out now, or None when the held record still is this claim."""
    if approval.unread_reason is not None or approval.approved_ticket_ids is None:
        return EnumLiveWriteRefusal.CLAIM_NOT_HELD, "the approval was not read"
    if claim.ticket_id != ticket_id:
        return EnumLiveWriteRefusal.CLAIM_NOT_HELD, "the claim names another ticket"
    if ticket_id not in approval.approved_ticket_ids:
        return EnumLiveWriteRefusal.CLAIM_NOT_HELD, "the approval was withdrawn"
    held = approval.entries.get(ticket_id)
    if held is None or held.state is not EnumApprovalEntryState.CLAIMED:
        state = "no entry" if held is None else held.state.value
        return EnumLiveWriteRefusal.CLAIM_NOT_HELD, f"the held entry is {state}"
    if not held.claim_unsent:
        sent = "none" if held.request is None else held.request.value
        return (
            EnumLiveWriteRefusal.CLAIM_NOT_HELD,
            f"the held claim's request is {sent}",
        )
    if (
        held.claim_write_id,
        held.run_id,
        held.grant_revision,
        held.valid_until,
    ) != (claim.write_id, claim.run_id, claim.grant_revision, claim.valid_until):
        return EnumLiveWriteRefusal.CLAIM_NOT_HELD, "the held claim is another one"
    if now >= held.valid_until:
        return EnumLiveWriteRefusal.CLAIM_EXPIRED, "the claim has expired"
    return None


def decide_live_write(request: ModelLiveWriteRequest) -> ModelLiveWriteDecision:
    if request.dry_run:
        return ModelLiveWriteDecision(write=False, refusal=None, detail="")
    if request.claim_required:
        return ModelLiveWriteDecision(
            write=False,
            refusal=EnumLiveWriteRefusal.NO_CLAIM,
            detail=f"{request.ticket_id}: a live close sends only through the claim's dispatch",
        )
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
                f"{request.ticket_id}: no approval record in {SETTING_ID}. Before one is stored: {DECISION_POINT}; "
                f"{CLAIM_POINT}."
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
