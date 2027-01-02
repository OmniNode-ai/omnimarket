# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The claim of a stored grant and its end (OMN-28562), made by the program that starts a live run.

The starter reads the grant and its revision and makes one compare-and-write on that revision, with a fresh write id:
this ticket's entry goes from approved to claimed, with the run, the time and the grant's ``valid_until`` copied. The
claim stands only when the store answers committed, not replayed, under that write id and record, one revision on. Any
other answer, a lost one included, is no claim: no run starts and the write is not tried again. So a withdrawal stored
before the claim always wins. The closer itself has no write on the approval, and its claimed run sends nothing.

A claim whose run died is ended by a person: ``settle_claim`` marks a claimed entry with nothing sent used, on the
revision the person read. A dispatch needs its own fresh commit on the revision it reads, so no later send of that run
is possible, whatever the run is doing. A sending entry is not settled and no command changes it.

The one request leaves through ``dispatch_claimed_close``, in the starter: it reads the ticket and the grant again,
writes the entry to sending with everything the request was decided on, by its own compare-and-write, and sends in the
same call. Only that call's fresh commit lets it send, once. With no terminal that says completed the entry stays
sending, the outcome is unknown, and nothing sends again or frees it. One failure frees it: ``TicketNotSentError``,
raised only when the bus did not open before the request was handed to the transport. Every other failure counts as sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Protocol, cast, runtime_checkable
from uuid import uuid4

from pydantic import ValidationError

from omnimarket.handlers.overlay_store.bus_opener import workspace_root
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.model_guarded_done import ModelExpectedTicket
from omnimarket.models.model_operating_limits import ModelSprintCloserRunLimits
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
    decide_live_write,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LIMITS_RECORD,
    ticket_payload,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_strict_approval import (
    SETTING_ID,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumApprovalEntryState,
    EnumClaimRequest,
    EnumLiveWriteRefusal,
    ModelCloseClaim,
    ModelCloseFrozen,
    ModelCloseReady,
    ModelCloseReport,
    ModelLiveApprovalReading,
    ModelLiveWriteRequest,
    ModelSprintCloserApprovalEntry,
    ModelSprintCloserLiveApproval,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
    TicketBusCallError,
    bus_ticket_call,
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


class TicketNotSentError(TicketBusCallError):
    """The request never left this process: the bus did not open before it was handed to the transport."""


# The closed list of failures proved to be before the send. Everything else counts as sent.
PROVED_UNSENT = (TicketNotSentError,)


def claim_ticket_call(
    *, bus_lane: str, timeout_s: float
) -> Callable[[ModelTicketWriteRequest], ModelScmTerminal]:
    """The claimed close's call: ``bus_ticket_call``, with the bus opened once before each request is handed to it.

    ``bus_ticket_call`` raises one error type while it opens, calls and closes, so a failure from it says nothing
    about whether the request was published, and it counts as sent. A bus that does not open beforehand raises
    ``TicketNotSentError``: at that point nothing has been handed over.
    """
    # Imported here: a test with a fake opener must not need a bus client.
    from omnimarket.delegated_test_loop import lane_bus

    send = bus_ticket_call(bus_lane=bus_lane, timeout_s=timeout_s)
    # The opener's parameters are bound from its signature, as ``bus_ticket_call`` binds them.
    names = tuple(inspect.signature(lane_bus.open_lab_run_bus).parameters)
    values = ("kafka", bus_lane, None, workspace_root(process_environment()))

    async def open_and_close() -> None:
        opener = cast(
            "Callable[..., contextlib.AbstractAsyncContextManager[object]]",
            lane_bus.open_lab_run_bus,
        )
        async with opener(**dict(zip(names, values, strict=True))):
            pass

    def call(request: ModelTicketWriteRequest) -> ModelScmTerminal:
        # The dispatch calls its port on a thread of its own, where no loop runs.
        try:
            asyncio.run(open_and_close())
        except Exception as exc:
            raise TicketNotSentError(
                f"ticket bus lane {bus_lane!r} did not open: {type(exc).__name__}"
            ) from exc
        return send(request)

    return call


async def read_claim_limits(
    store: ProtocolClaimStore,
) -> tuple[ModelSprintCloserRunLimits, int]:
    """The stored limits and the revision of the record they are, from one read; unread raises before a claim."""
    unread = f"LIMITS_UNREAD: record={LIMITS_RECORD}"
    try:
        record = await store.read_current(LIMITS_RECORD)
        if record is None:
            raise CloseClaimRefusedError(f"{unread}: the store holds no record of it")
        revision = record.get("revision")
        if type(revision) is not int or revision < 1:
            raise CloseClaimRefusedError(f"{unread}: its revision is no whole number")
        return ModelSprintCloserRunLimits.model_validate(
            record.get("document")
        ), revision
    except CloseClaimRefusedError:
        raise
    except ValidationError as exc:
        keys = sorted(
            {str(e["loc"][0]) if e["loc"] else "<document>" for e in exc.errors()}
        )
        raise CloseClaimRefusedError(
            f"{unread}: missing or invalid: {','.join(keys)}"
        ) from None
    except Exception as exc:
        raise CloseClaimRefusedError(
            f"{unread}: the settings store did not answer ({type(exc).__name__})"
        ) from None


def claim_workflow_id(claim: ModelCloseClaim) -> str:
    """The one workflow that may send under ``claim``: another claim, ticket or run is another id."""
    return (
        f"sprint-closer-claim-{claim.grant_revision}-{claim.write_id}"
        f"-{claim.ticket_id}-{claim.run_id}"
    )


async def _read_grant(
    store: ProtocolClaimStore,
) -> tuple[int, ModelSprintCloserLiveApproval]:
    """The record as held now; a store that does not answer raises its own error."""
    record = await store.read_current(SETTING_ID)
    if record is None:
        raise CloseClaimRefusedError(
            f"no grant stands ({EnumLiveWriteRefusal.NO_APPROVAL.value}): no approval record is stored "
            f"in {SETTING_ID}"
        )
    unread = f"{EnumLiveWriteRefusal.APPROVAL_UNREAD.value}: record {SETTING_ID}"
    revision = record.get("revision")
    if type(revision) is not int or revision < 1:
        raise CloseClaimRefusedError(f"{unread}: its revision is no whole number")
    try:
        approval = ModelSprintCloserLiveApproval.model_validate(record.get("document"))
    except ValidationError as exc:
        # The field and the rule it broke; no stored value is repeated.
        why = "; ".join(
            f"{'.'.join(str(part) for part in e['loc']) or '<document>'}: {e['msg']}"
            for e in exc.errors()
        )
        raise CloseClaimRefusedError(f"{unread} is malformed: {why}"[:400]) from None
    return revision, approval


async def _read_grant_or_refuse(
    store: ProtocolClaimStore,
) -> tuple[int, ModelSprintCloserLiveApproval]:
    """``_read_grant`` for a command a person typed: every failure is a refusal that says why."""
    try:
        return await _read_grant(store)
    except CloseClaimRefusedError:
        raise
    except Exception as exc:
        raise CloseClaimRefusedError(
            f"{EnumLiveWriteRefusal.APPROVAL_UNREAD.value}: record {SETTING_ID} was not read "
            f"({type(exc).__name__})"
        ) from None


async def _write_entry(
    store: ProtocolClaimStore,
    *,
    held: ModelSprintCloserLiveApproval,
    ticket_id: str,
    entry: ModelSprintCloserApprovalEntry,
    based_on_revision: int,
    write_id: str,
    now: datetime,
    actor: str = STARTER_ACTOR,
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
        loaded_by=actor,
        loaded_at=now,
        operator_paths=("entries",),
        write_id=write_id,
        based_on_revision=based_on_revision,
        audit=ModelOverlaySettingAudit(
            overlay_id=SETTING_ID,
            key="entries",
            setting_path=f"entries/{ticket_id}",
            actor=actor,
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
    limits_revision: int,
) -> ModelCloseClaim:
    """Claim ``ticket_id``'s grant for one run, or raise ``CloseClaimRefusedError``."""
    revision, held = await _read_grant_or_refuse(store)
    # The list is judged by the classification the writes use, so a refusal names its case.
    listed = decide_live_write(
        ModelLiveWriteRequest(
            dry_run=False,
            ticket_id=ticket_id,
            approval=ModelLiveApprovalReading(
                approved_ticket_ids=held.approved_ticket_ids
            ),
        )
    )
    if listed.refusal is not None:
        raise CloseClaimRefusedError(
            f"no grant stands ({listed.refusal.value}): {listed.detail}"
        )
    entry = held.entries.get(ticket_id)
    if entry is None:
        raise CloseClaimRefusedError(
            f"{ticket_id}: no grant stands: {SETTING_ID} holds no entry for it"
        )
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
        limits_revision=limits_revision,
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
            limits_revision=limits_revision,
        ),
        based_on_revision=revision,
        write_id=write_id,
        now=now,
    )
    return claim


async def settle_claim(
    store: ProtocolClaimStore,
    *,
    ticket_id: str,
    expected_revision: int,
    write_id: str,
    now: datetime,
) -> int:
    """End one claimed entry with nothing sent, on the revision its caller read; the new revision.

    One compare-and-write and no send. Every other state, and every other revision, raises ``CloseClaimRefusedError``
    and writes nothing. A withdrawn ticket's claim is ended too: the list is not asked.
    """
    revision, held = await _read_grant_or_refuse(store)
    if revision != expected_revision:
        raise CloseClaimRefusedError(
            f"{ticket_id}: the record {SETTING_ID} is at revision {revision}, not {expected_revision}; "
            "nothing was written: read it again"
        )
    entry = held.entries.get(ticket_id)
    if entry is None:
        raise CloseClaimRefusedError(f"{ticket_id}: no entry to settle")
    if not entry.claim_unsent:
        sent = "none" if entry.request is None else entry.request.value
        raise CloseClaimRefusedError(
            f"{ticket_id}: the grant is {entry.state.value} (request {sent}); only a claimed grant with nothing "
            "sent is settled; nothing was written"
        )
    await _write_entry(
        store,
        held=held,
        ticket_id=ticket_id,
        entry=entry.model_copy(
            update={
                "state": EnumApprovalEntryState.USED,
                "request": EnumClaimRequest.NOT_SENT,
            }
        ),
        based_on_revision=expected_revision,
        write_id=write_id,
        now=now,
    )
    return expected_revision + 1


async def mark_claim_used(
    store: ProtocolClaimStore,
    claim: ModelCloseClaim,
    *,
    write_id: str,
    now: datetime,
) -> bool:
    """Mark a claim that sent nothing used, only while the held entry is still this claim.

    False when the entry is not this claim's to end or the write was not committed; a store that does not answer raises.
    """
    try:
        revision, held = await _read_grant(store)
        entry = held.entries.get(claim.ticket_id)
        if (
            entry is None
            or not entry.claim_unsent
            or entry.claim_write_id != claim.write_id
            or claim.ticket_id not in held.approved_ticket_ids
        ):
            return False
        await _write_entry(
            store,
            held=held,
            ticket_id=claim.ticket_id,
            entry=entry.model_copy(
                update={
                    "state": EnumApprovalEntryState.USED,
                    "request": EnumClaimRequest.NOT_SENT,
                }
            ),
            based_on_revision=revision,
            write_id=write_id,
            now=now,
        )
    except CloseClaimRefusedError:
        return False
    return True


async def _read_ticket(
    port: Callable[[ModelTicketWriteRequest], ModelScmTerminal],
    ticket_id: str,
    lane: str,
    *,
    judging: bool = False,
) -> tuple[str | None, str | None, ModelExpectedTicket | None]:
    """The ticket's state, assignee and optional judging evidence read through the port now; None for each one not read.

    An unassigned ticket reads an empty assignee. ``TicketNotSentError`` is raised to the caller: nothing was sent.
    """
    request = ModelTicketWriteRequest.model_validate(
        {
            **ticket_payload("read", ticket_id, judging=judging),
            "correlation_id": uuid4(),
            "requested_by_lane": lane,
        }
    )
    try:
        terminal = await asyncio.to_thread(port, request)
        if terminal.failed or terminal.payload.get("outcome") != "completed":
            return None, None, None
        result = terminal.payload.get("result")
        if not isinstance(result, Mapping):
            return None, None, None
        if result.get("ticket_id") != ticket_id:
            return None, None, None
        state, assignee = result.get("ticket_status"), result.get("assignee")
        evidence = result.get("judged")
        expected = (
            ModelExpectedTicket.model_validate(evidence)
            if judging and evidence is not None
            else None
        )
    except PROVED_UNSENT:
        raise
    except Exception:  # a read that fails is unread
        return None, None, None
    return (
        state if isinstance(state, str) and state else None,
        assignee if isinstance(assignee, str) else None,
        expected,
    )


async def release_unsent_claim(
    store: ProtocolClaimStore,
    claim: ModelCloseClaim,
    clock: Callable[[], datetime],
) -> bool:
    """Back to approved after a failure proved before the send, only while the entry is this claim's and stands."""
    try:
        revision, held = await _read_grant(store)
        entry = held.entries.get(claim.ticket_id)
        if (
            entry is None
            or not (entry.claim_unsent or entry.state is EnumApprovalEntryState.SENDING)
            or entry.claim_write_id != claim.write_id
            or claim.ticket_id not in held.approved_ticket_ids
        ):
            return False
        await _write_entry(
            store,
            held=held,
            ticket_id=claim.ticket_id,
            entry=ModelSprintCloserApprovalEntry(
                state=EnumApprovalEntryState.APPROVED, valid_until=entry.valid_until
            ),
            based_on_revision=revision,
            write_id=str(uuid4()),
            now=clock(),
        )
    except Exception:  # not released: the claim stays spent and nothing is sent
        return False
    return True


def _difference(
    ready: ModelCloseReady, state: str | None, assignee: str | None
) -> str | None:
    """How the ticket as read now differs from what the request was decided on; None when it does not."""
    if state is None:
        return "the judged ticket was not read"
    if state == "Done":
        return "the ticket reads Done already"
    if state != ready.ticket_state:
        return f"the ticket moved to {state} after it was judged"
    if assignee is None:
        return "the ticket's assignee was not read"
    if assignee != ready.assignee:
        return "the ticket was reassigned after it was judged"
    return None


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

    async def not_sent(exc: BaseException, note: str = "") -> ModelCloseReport:
        released = await release_unsent_claim(store, claim, clock)
        kept = "the grant stands again" if released else "the claim stays spent"
        unrecorded = ""
        if not released:
            why = await _end_sending(store, claim, clock, EnumClaimRequest.NOT_SENT)
            unrecorded = f"; its end was not recorded: {why}" if why else ""
        return refused(f"{note}nothing was sent, {kept}: {exc}{unrecorded}"[:300])

    if ready.ticket_id != ticket_id:
        return refused("the ready answer names another ticket")
    if ready.verdict_home != verdict_home:
        return refused("the run recorded its verdicts in another state directory")
    if ready.expected is None:
        return refused("the judged ticket evidence is missing")
    try:
        before, assignee, seen = await _read_ticket(port, ticket_id, lane, judging=True)
    except PROVED_UNSENT as exc:
        return await not_sent(exc)
    difference = _difference(ready, before, assignee)
    if difference is not None:
        return refused(difference, observed_done=True if before == "Done" else None)
    if seen != ready.expected:
        return refused("the judged ticket evidence changed or could not be read")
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
    # Built before the commit, so a request that cannot be built spends nothing on a send. Its key carries the claim:
    # a new grant of a reopened ticket is never answered with an earlier grant's success.
    request = ModelTicketWriteRequest.model_validate(
        {
            **ticket_payload(
                "transition",
                ticket_id,
                state="Done",
                expected=ready.expected.model_dump(mode="json"),
            ),
            "idempotency_key": f"{ticket_id}:transition:{claim.write_id}",
            "correlation_id": uuid4(),
            "requested_by_lane": lane,
        }
    )
    frozen = ModelCloseFrozen(
        ticket_id=ticket_id,
        ticket_state=ready.ticket_state,
        expected=ready.expected,
        assignee=ready.assignee,
        verdict_digest=""
        if ready.verdict is None
        else hashlib.sha256(ready.verdict.model_dump_json().encode()).hexdigest(),
        verdict_home=ready.verdict_home,
        evidence_head=ready.evidence_head,
        limits_revision=claim.limits_revision,
        grant_revision=claim.grant_revision,
        claim_write_id=claim.write_id,
    )
    try:
        await _write_entry(
            store,
            held=held,
            ticket_id=ticket_id,
            entry=entry.model_copy(
                update={
                    "state": EnumApprovalEntryState.SENDING,
                    "frozen": frozen,
                    "request": EnumClaimRequest.MAYBE_SENT,
                }
            ),
            based_on_revision=revision,
            write_id=str(uuid4()),
            now=clock(),
        )
    except CloseClaimRefusedError as exc:
        return refused(str(exc))
    # Only the call that committed writes the verdict, so a call that lost leaves another run's record alone.
    try:
        previous = verdicts.read(ticket_id)
        verdicts.put(ticket_id, ready.verdict)
    except (OSError, ValueError) as exc:
        return await not_sent(exc)

    def put_back() -> str:
        """The record as it was before this call; why it was not put back, or an empty text."""
        try:
            verdicts.put(ticket_id, previous)
        except (OSError, ValueError) as exc:
            return f"the previous verdict was not put back ({type(exc).__name__}); "
        return ""

    # Judged after the record is written: the last thing before the send.
    if clock() >= claim.valid_until:
        unrestored = put_back()
        # This call committed and has not sent, so it is certain that nothing was sent.
        why = await _end_sending(store, claim, clock, EnumClaimRequest.NOT_SENT)
        unrecorded = f"; its end was not recorded: {why}" if why else ""
        return refused(
            f"{unrestored}the claim expired at its commit; nothing was sent{unrecorded}"[
                :300
            ]
        )
    try:
        terminal = await asyncio.to_thread(port, request)
    except PROVED_UNSENT as exc:
        return await not_sent(exc, put_back())
    except Exception as exc:  # no terminal: the write may still happen
        return refused(
            f"no answer ({type(exc).__name__}); the claim stays sending",
            requested=True,
            unknown_outcome=True,
        )
    completed = not terminal.failed and terminal.payload.get("outcome") == "completed"
    try:
        after, _, _ = await _read_ticket(port, ticket_id, lane)
    except PROVED_UNSENT:
        after = None
    # A completed answer keeps the new record even where the ticket does not read Done yet.
    unrestored = ""
    if not completed and after is not None and after != "Done":
        unrestored = put_back()
    if not completed:
        return refused(
            f"{unrestored}the write node did not say completed; the claim stays sending",
            requested=True,
            unknown_outcome=True,
            observed_done=None if after is None else after == "Done",
        )
    why = await _end_sending(store, claim, clock, EnumClaimRequest.ANSWERED)
    return ModelCloseReport(
        requested=True,
        acknowledged=True,
        changed_by_run=after == "Done",
        observed_done=None if after is None else after == "Done",
        not_recorded=why is not None,
        detail="" if why is None else f"sent, not recorded: {why}"[:300],
    )


async def _end_sending(
    store: ProtocolClaimStore,
    claim: ModelCloseClaim,
    clock: Callable[[], datetime],
    request: EnumClaimRequest,
) -> str | None:
    """sending to used, only while the held entry is still this claim's; why it was not stored, or None."""
    try:
        revision, held = await _read_grant(store)
        entry = held.entries.get(claim.ticket_id)
        if (
            entry is None
            or entry.state is not EnumApprovalEntryState.SENDING
            or entry.claim_write_id != claim.write_id
        ):
            return "the held entry is no longer this claim's"
        await _write_entry(
            store,
            held=held,
            ticket_id=claim.ticket_id,
            entry=entry.model_copy(
                update={"state": EnumApprovalEntryState.USED, "request": request}
            ),
            based_on_revision=revision,
            write_id=str(uuid4()),
            now=clock(),
        )
    except Exception as exc:  # the entry staying sending sends nothing
        cause = exc.__cause__ or exc
        return f"{type(cause).__name__}: {cause}"
    return None
