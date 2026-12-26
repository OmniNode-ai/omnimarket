# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The claim of a stored grant and its end (OMN-28562), made by the program that starts a live run.

The starter reads the grant and its revision and makes one compare-and-write on that revision, with a fresh write id:
this ticket's entry goes from approved to claimed, with the run, the time and the grant's ``valid_until`` copied. The
claim stands only when the store answers committed, not replayed, under that write id and record, one revision on. Any
other answer, a lost one included, is no claim: no run starts and the write is not tried again. So a withdrawal stored
before the claim always wins. The closer itself has no write on the approval.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Protocol, runtime_checkable

from omnimarket.models.overlay_store import (
    EnumOverlayWriteOutcome,
    ModelOverlaySettingAudit,
    ModelOverlayStoreWrite,
    ModelOverlayWriteReply,
    document_digest,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_strict_approval import (
    SETTING_ID,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumApprovalEntryState,
    ModelCloseClaim,
    ModelSprintCloserApprovalEntry,
    ModelSprintCloserLiveApproval,
)

# Who the store's audit row names for the starter's two writes.
STARTER_ACTOR = "sprint-closer-run-starter"


class CloseClaimRefusedError(RuntimeError):
    """No claim was taken; no run may start and nothing is tried again."""


@runtime_checkable
class ProtocolClaimStore(Protocol):
    """The settings store's read and its compare-and-write."""

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None: ...

    async def apply_write(
        self, write: ModelOverlayStoreWrite
    ) -> ModelOverlayWriteReply: ...


def claim_workflow_id(claim: ModelCloseClaim) -> str:
    """The one workflow that may send under ``claim``: another claim, ticket or run is another id."""
    return (
        f"sprint-closer-claim-{claim.grant_revision}-{claim.write_id}"
        f"-{claim.ticket_id}-{claim.run_id}"
    )


async def _read_grant(
    store: ProtocolClaimStore,
) -> tuple[int, ModelSprintCloserLiveApproval]:
    record = await store.read_current(SETTING_ID)
    if record is None:
        raise CloseClaimRefusedError("no approval record is stored")
    revision = record.get("revision")
    if type(revision) is not int or revision < 1:
        raise CloseClaimRefusedError("the record's revision is no whole number")
    return revision, ModelSprintCloserLiveApproval.model_validate(
        record.get("document")
    )


async def _write_entry(
    store: ProtocolClaimStore,
    *,
    held: ModelSprintCloserLiveApproval,
    ticket_id: str,
    entry: ModelSprintCloserApprovalEntry,
    based_on_revision: int,
    write_id: str,
    now: datetime,
) -> None:
    """One compare-and-write of one ticket's entry; anything but a fresh commit raises."""
    previous = held.entries.get(ticket_id)
    document = held.model_copy(
        update={"entries": {**held.entries, ticket_id: entry}}
    ).model_dump(mode="json")
    digest = document_digest(document)
    write = ModelOverlayStoreWrite(
        overlay_id=SETTING_ID,
        digest=digest,
        document=document,
        source_ref="operator-set",
        loaded_by=STARTER_ACTOR,
        loaded_at=now,
        operator_paths=("entries",),
        write_id=write_id,
        based_on_revision=based_on_revision,
        audit=ModelOverlaySettingAudit(
            overlay_id=SETTING_ID,
            key="entries",
            setting_path=f"entries/{ticket_id}",
            actor=STARTER_ACTOR,
            previous_present=previous is not None,
            previous_value=None
            if previous is None
            else previous.model_dump(mode="json"),
            new_value=entry.model_dump(mode="json"),
            document_digest=digest,
            set_at=now,
        ),
    )
    try:
        reply = await store.apply_write(write)
    except Exception as exc:  # a lost answer is an unknown outcome: never tried again
        raise CloseClaimRefusedError(
            f"the store gave no answer ({type(exc).__name__}); outcome unknown"
        ) from exc
    if (
        reply.outcome is not EnumOverlayWriteOutcome.COMMITTED
        or reply.replayed
        or reply.write_id != write_id
        or reply.overlay_id != SETTING_ID
        or reply.revision != based_on_revision + 1
    ):
        raise CloseClaimRefusedError(
            f"not committed fresh: {reply.outcome.value}, replayed={reply.replayed}, "
            f"revision {reply.revision} on {based_on_revision}"
        )


async def claim_close(
    store: ProtocolClaimStore,
    *,
    ticket_id: str,
    run_id: str,
    write_id: str,
    now: datetime,
) -> ModelCloseClaim:
    """Claim ``ticket_id``'s grant for one run, or raise ``CloseClaimRefusedError``."""
    revision, held = await _read_grant(store)
    entry = held.entries.get(ticket_id)
    if ticket_id not in held.approved_ticket_ids or entry is None:
        raise CloseClaimRefusedError(f"{ticket_id}: no grant stands")
    if entry.state is not EnumApprovalEntryState.APPROVED:
        raise CloseClaimRefusedError(f"{ticket_id}: the grant is {entry.state.value}")
    if now >= entry.valid_until:
        raise CloseClaimRefusedError(f"{ticket_id}: the grant has expired")
    claim = ModelCloseClaim(
        ticket_id=ticket_id,
        run_id=run_id,
        write_id=write_id,
        grant_revision=revision,
        claimed_at=now,
        valid_until=entry.valid_until,
    )
    await _write_entry(
        store,
        held=held,
        ticket_id=ticket_id,
        entry=ModelSprintCloserApprovalEntry(
            state=EnumApprovalEntryState.CLAIMED,
            valid_until=entry.valid_until,
            grant_revision=revision,
            run_id=run_id,
            claim_write_id=write_id,
            claimed_at=now,
        ),
        based_on_revision=revision,
        write_id=write_id,
        now=now,
    )
    return claim


async def mark_claim_used(
    store: ProtocolClaimStore,
    claim: ModelCloseClaim,
    *,
    write_id: str,
    now: datetime,
) -> bool:
    """Mark the claim used, only while the held entry is still this claim and nothing was stored since it was read."""
    try:
        revision, held = await _read_grant(store)
        entry = held.entries.get(claim.ticket_id)
        if (
            entry is None
            or entry.state is not EnumApprovalEntryState.CLAIMED
            or entry.claim_write_id != claim.write_id
            or claim.ticket_id not in held.approved_ticket_ids
        ):
            return False
        await _write_entry(
            store,
            held=held,
            ticket_id=claim.ticket_id,
            entry=entry.model_copy(update={"state": EnumApprovalEntryState.USED}),
            based_on_revision=revision,
            write_id=write_id,
            now=now,
        )
    except CloseClaimRefusedError:
        return False
    return True
