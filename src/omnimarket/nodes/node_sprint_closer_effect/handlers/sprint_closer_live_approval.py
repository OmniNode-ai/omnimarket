# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a live run may write for a ticket (OMN-28496), and how the closer reads a stored record (OMN-28333).

A live run writes only for a ticket the stored approval names. The decision is one pure function; the reader reads the
record again for every write, from the settings store only, so a withdrawn approval stops the next write.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import resources
from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_fresh_snapshot_overlay,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumLiveWriteRefusal,
    ModelLiveApprovalReading,
    ModelLiveWriteDecision,
    ModelLiveWriteRequest,
    ModelSprintCloserLiveApproval,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

SETTING_ID = "sprint_closer_live_approval"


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
