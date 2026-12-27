# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The claim of a stored grant and its end (OMN-28562), made by the program that starts a live run.

The starter reads the grant and its revision and makes one compare-and-write on that revision, with a fresh write id:
this ticket's entry goes from approved to claimed, with the run, the time and the grant's ``valid_until`` copied. The
claim stands only when the store answers committed, not replayed, under that write id and record, one revision on. Any
other answer, a lost one included, is no claim: no run starts and the write is not tried again. So a withdrawal stored
before the claim always wins. The closer itself has no write on the approval, and its claimed run sends nothing.

The one request leaves through ``dispatch_claimed_close``, in the starter: it writes the entry to sending by its own
compare-and-write and sends in the same call. Only that call's fresh commit lets it send, once. With no terminal that
says completed the entry stays sending, the outcome is unknown, and nothing sends again or frees it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import uuid4

from omnimarket.models.overlay_store import (
    EnumOverlayWriteOutcome,
    ModelOverlaySettingAudit,
    ModelOverlayStoreWrite,
    ModelOverlayWriteReply,
    document_digest,
)
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
    DoneVerdictStore,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_live_approval import (
    claim_hold_refusal,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    ticket_payload,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_strict_approval import (
    SETTING_ID,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumApprovalEntryState,
    ModelCloseClaim,
    ModelCloseReady,
    ModelCloseReport,
    ModelLiveApprovalReading,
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


async def _ticket_state(
    port: Callable[[ModelTicketWriteRequest], ModelScmTerminal],
    ticket_id: str,
    lane: str,
) -> str | None:
    """The ticket's state read through the port now; None when it was not read."""
    request = ModelTicketWriteRequest.model_validate(
        {
            **ticket_payload("read", ticket_id),
            "correlation_id": uuid4(),
            "requested_by_lane": lane,
        }
    )
    try:
        terminal = await asyncio.to_thread(port, request)
        if terminal.failed or terminal.payload.get("outcome") != "completed":
            return None
        result = terminal.payload.get("result")
        state = result.get("ticket_status") if isinstance(result, Mapping) else None
    except Exception:  # a read that fails is unread
        return None
    return state if isinstance(state, str) and state else None


async def dispatch_claimed_close(
    store: ProtocolClaimStore,
    port: Callable[[ModelTicketWriteRequest], ModelScmTerminal],
    claim: ModelCloseClaim,
    ready: ModelCloseReady,
    *,
    verdicts: DoneVerdictStore,
    verdict_home: str,
    clock: Callable[[], datetime],
    lane: str,
) -> ModelCloseReport:
    """Use ``claim`` up and send its one state change, in this one call. ``port`` publishes once and never resends."""
    ticket_id = claim.ticket_id

    def refused(why: str, **facts: object) -> ModelCloseReport:
        return ModelCloseReport.model_validate({"detail": why, **facts})

    if ready.ticket_id != ticket_id:
        return refused("the ready answer names another ticket")
    if ready.verdict_home != verdict_home:
        return refused("the run recorded its verdicts in another state directory")
    before = await _ticket_state(port, ticket_id, lane)
    if before is None:
        return refused("the ticket was not read")
    if before == "Done":
        return refused("the ticket reads Done already", observed_done=True)
    if before != ready.ticket_state:
        return refused(f"the ticket moved to {before} after it was judged")
    try:
        revision, held = await _read_grant(store)
        reading = ModelLiveApprovalReading(
            approved_ticket_ids=held.approved_ticket_ids, entries=held.entries
        )
    except Exception as exc:  # unread: nothing is committed and nothing is sent
        return refused(f"the approval was not read ({type(exc).__name__})")
    hold = claim_hold_refusal(reading, claim, ticket_id, clock())
    if hold is not None:
        return refused(hold[1])
    entry = held.entries[ticket_id]
    previous = verdicts.read(ticket_id)
    verdicts.put(ticket_id, ready.verdict)
    try:
        await _write_entry(
            store,
            held=held,
            ticket_id=ticket_id,
            entry=entry.model_copy(update={"state": EnumApprovalEntryState.SENDING}),
            based_on_revision=revision,
            write_id=str(uuid4()),
            now=clock(),
        )
    except CloseClaimRefusedError as exc:
        verdicts.put(ticket_id, previous)
        return refused(str(exc))
    if clock() >= claim.valid_until:
        verdicts.put(ticket_id, previous)
        return refused("the claim expired at its commit; nothing was sent")
    request = ModelTicketWriteRequest.model_validate(
        {
            **ticket_payload("transition", ticket_id, state="Done"),
            "correlation_id": uuid4(),
            "requested_by_lane": lane,
        }
    )
    try:
        terminal = await asyncio.to_thread(port, request)
    except Exception as exc:  # no terminal: the write may still happen
        return refused(
            f"no answer ({type(exc).__name__}); the claim stays sending",
            requested=True,
            unknown_outcome=True,
        )
    completed = not terminal.failed and terminal.payload.get("outcome") == "completed"
    after = await _ticket_state(port, ticket_id, lane)
    # A completed answer keeps the new record even where the ticket does not read Done yet.
    if not completed and after is not None and after != "Done":
        verdicts.put(ticket_id, previous)
    if not completed:
        return refused(
            "the write node did not say completed; the claim stays sending",
            requested=True,
            unknown_outcome=True,
            observed_done=None if after is None else after == "Done",
        )
    detail = "" if await _mark_sent_used(store, claim, clock) else "not marked used"
    return ModelCloseReport(
        requested=True,
        acknowledged=True,
        changed_by_run=after == "Done",
        observed_done=None if after is None else after == "Done",
        detail=detail,
    )


async def _mark_sent_used(
    store: ProtocolClaimStore,
    claim: ModelCloseClaim,
    clock: Callable[[], datetime],
) -> bool:
    """sending to used, only while the held entry is still this claim's."""
    try:
        revision, held = await _read_grant(store)
        entry = held.entries.get(claim.ticket_id)
        if (
            entry is None
            or entry.state is not EnumApprovalEntryState.SENDING
            or entry.claim_write_id != claim.write_id
        ):
            return False
        await _write_entry(
            store,
            held=held,
            ticket_id=claim.ticket_id,
            entry=entry.model_copy(update={"state": EnumApprovalEntryState.USED}),
            based_on_revision=revision,
            write_id=str(uuid4()),
            now=clock(),
        )
    except (
        Exception
    ):  # the request is answered; the entry staying sending sends nothing
        return False
    return True
