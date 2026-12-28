# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerPlacerRowReducer: everything that is decided for one line of the placer's queue.

REDUCER, Definition-B: ``handle(ModelPlacerRowRequest) -> ModelPlacerRowDecision``. It reads no clock, no store and no
target, keeps nothing between calls and never sends a job. Every time value comes in with the event, and whether a lease
has run out is the store's answer carried by the event. The rules are those of the queue's checked model.
A draft: nothing calls it.
"""

from __future__ import annotations

from datetime import datetime

from omnimarket.nodes.node_placer_row_reducer.models.model_placer_row import (
    Assignment,
    AssignmentFacts,
    AssignmentField,
    EventKind,
    Hold,
    HoldReason,
    IntentKind,
    LeaseAnswer,
    ModelPlacerRowDecision,
    ModelPlacerRowRequest,
    Outcome,
    Phase,
    PlacerIntent,
    PlacerRow,
    PlacerRowEvent,
    PlacerStep,
    Provenance,
    Reason,
    RevocationCause,
    RunIdentity,
    SlotReading,
    StartSeen,
    TextRevision,
    Verdict,
)


class HandlerPlacerRowReducer:
    """Decide one event for one queue line."""

    def handle(self, request: ModelPlacerRowRequest) -> ModelPlacerRowDecision:
        """The border first, then the event's function; only an applied answer changes the row or has intents."""
        row, event = request.row, request.event
        if not row_is_valid(row):
            return ModelPlacerRowDecision(
                row=row, intents=(), reason=Reason.INVALID_ROW
            )
        step = _decide(row, event)
        reason, field = _name_field(row, event, step.reason)
        if reason is not Reason.APPLIED:
            return ModelPlacerRowDecision(
                row=row, intents=(), reason=reason, field=field
            )
        intents = intents_for(row, request.row_version, event, step.row)
        return ModelPlacerRowDecision(row=step.row, intents=intents, reason=reason)


# The events whose function compares a run with the marked assignment.
_RUN_KINDS = frozenset(
    {
        EventKind.REVIEW_LEASE_ASKED,
        EventKind.CONSUME_ASKED,
        EventKind.SEEN_RUNNING,
        EventKind.RECEIPT_READ,
        EventKind.SLOT_REVOKED,
        EventKind.AUDITED_EXIT,
    }
)


def _name_field(
    row: PlacerRow, event: PlacerRowEvent, reason: Reason
) -> tuple[Reason, AssignmentField | None]:
    """The reason of the answer and, when a field of the assignment is why, that field.

    A mark whose facts leave a part out is refused before its function (see
    ``_decide``). For an event that reports a run, the numbers are compared
    first, then a missing part, then a different one (``field_answer``).
    """
    if event.kind is EventKind.MARKED:
        if reason is Reason.INVALID_EVENT and event.facts is not None:
            return reason, first_missing_field(event.facts)
        return reason, None
    a = row.assignment
    if event.kind not in _RUN_KINDS or event.run is None or a is None:
        return reason, None
    return field_answer(
        a.facts, event.run.facts, event.run.attempt != a.attempt, reason
    )


def _decide(row: PlacerRow, event: PlacerRowEvent) -> PlacerStep:
    """Hand the event to its kind's function; a needed field left out is invalid_event."""
    match event.kind:
        case EventKind.LEASE_ASKED:
            if event.holder is None or event.lease is None or event.slot is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_lease_asked(row, event.holder, event.lease, event.slot)
        case EventKind.REVIEW_LEASE_ASKED:
            if (
                event.provenance is None
                or event.holder is None
                or event.lease is None
                or event.run is None
                or event.outcome is None
                or event.slot is None
            ):
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_review_lease_asked(
                row,
                event.provenance,
                event.holder,
                event.lease,
                event.run,
                event.outcome,
                event.slot,
            )
        case EventKind.LEASE_RENEWED:
            if event.holder is None or event.lease_number is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_lease_renewed(row, event.holder, event.lease_number)
        case EventKind.LEASE_LAPSED:
            if event.holder is None or event.lease_number is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_lease_lapsed(row, event.holder, event.lease_number, event.at)
        case EventKind.MARKED:
            if (
                event.holder is None
                or event.lease_number is None
                or event.grant_id is None
                or event.assignment_digest is None
                or (
                    event.facts is not None
                    and first_missing_field(event.facts) is not None
                )
            ):
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            step = on_marked(
                row,
                event.holder,
                event.lease_number,
                event.grant_id,
                event.assignment_digest,
            )
            return _keep_facts(step, event.facts)
        case EventKind.CONSUME_ASKED:
            if event.holder is None or event.lease is None or event.run is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_consume_asked(row, event.holder, event.lease, event.run)
        case EventKind.HANDED_BACK:
            if event.holder is None or event.lease_number is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_handed_back(row, event.holder, event.lease_number)
        case EventKind.RELEASE_ASKED:
            if event.holder is None or event.lease_number is None or event.slot is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_release_asked(row, event.holder, event.lease_number, event.slot)
        case EventKind.RESET_ASKED:
            if event.slot is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_reset_asked(row, event.slot)
        case EventKind.READ_ABSENT:
            if (
                event.provenance is None
                or event.holder is None
                or event.lease_number is None
            ):
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_read_absent(
                row, event.provenance, event.holder, event.lease_number, event.at
            )
        case EventKind.SEEN_RUNNING:
            if event.provenance is None or event.run is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_seen_running(row, event.provenance, event.run, event.at)
        case EventKind.RECEIPT_READ:
            if (
                event.provenance is None
                or event.holder is None
                or event.lease_number is None
                or event.lease is None
                or event.run is None
                or event.outcome is None
                or event.slot is None
            ):
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_receipt_read(
                row,
                event.provenance,
                event.holder,
                event.lease_number,
                event.lease,
                event.run,
                event.outcome,
                event.slot,
                event.at,
            )
        case EventKind.SLOT_REVOKED:
            if event.provenance is None or event.run is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_slot_revoked(row, event.provenance, event.run)
        case EventKind.REVOCATION_DUE:
            if event.cause is None or event.lease is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_revocation_due(row, event.cause, event.lease)
        case EventKind.TARGET_UNREADABLE:
            return on_target_unreadable(row)
        case EventKind.TEXT_ACCEPTED:
            if event.text is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_text_accepted(row, event.text)
        case EventKind.TEXT_REJECTED:
            if event.text is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_text_rejected(row, event.text)
        case EventKind.TEXT_DERIVED:
            if event.source_number is None or event.text is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_text_derived(row, event.source_number, event.text)
        case EventKind.VERDICT:
            if (
                event.verdict is None
                or event.read_revision is None
                or event.read_send_number is None
            ):
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            if event.verdict is Verdict.REPLACE and event.text is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_verdict(
                row,
                event.verdict,
                event.read_revision,
                event.read_send_number,
                event.text,
            )
        case EventKind.AUDITED_EXIT:
            if (
                event.provenance is None
                or event.run is None
                or event.slot is None
                or event.no_process is None
            ):
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_audited_exit(
                row, event.provenance, event.run, event.slot, event.no_process
            )
        case EventKind.WRAPPER_ANSWERED:
            if event.provenance is None or event.run is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_wrapper_answered(row, event.provenance, event.run)
        case EventKind.PLACEMENT_VERDICT:
            if event.provenance is None or event.run is None:
                return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
            return on_placement_verdict(row, event.provenance, event.run)


def _keep_facts(step: PlacerStep, facts: AssignmentFacts | None) -> PlacerStep:
    """An applied mark keeps the assignment's facts in its assignment."""
    assignment = step.row.assignment
    if step.reason is not Reason.APPLIED or facts is None or assignment is None:
        return step
    kept = assignment.model_copy(update={"facts": facts})
    return PlacerStep(
        row=step.row.model_copy(update={"assignment": kept}), reason=step.reason
    )


def row_is_valid(row: PlacerRow) -> bool:
    """True when the row keeps every one of these, else False.
    1. consumed True needs an assignment (assignment is not None).
    2. a pending text needs consumed True, and pending.number is greater than accepted.number.
    3. a hold needs consumed True.
    4. a start_seen needs consumed True.
    5. attempt is at least 1 and at most attempts_allowed + send_number.
    6. send_number and lease_number are not negative; accepted.number is at least 1.
    7. when there is an assignment, assignment.send_number equals row.send_number and assignment.attempt equals row.attempt.
    8. when consumed is True and there is an assignment, assignment.revision equals accepted.number."""
    if row.consumed and row.assignment is None:
        return False
    if row.pending is not None:
        if not row.consumed:
            return False
        if row.pending.number <= row.accepted.number:
            return False
    if row.hold is not None and (not row.consumed):
        return False
    if row.start_seen is not None and (not row.consumed):
        return False
    if row.attempt < 1 or row.attempt > row.attempts_allowed + row.send_number:
        return False
    if row.send_number < 0 or row.lease_number < 0 or row.accepted.number < 1:
        return False
    if row.assignment is not None:
        if row.assignment.send_number != row.send_number:
            return False
        if row.assignment.attempt != row.attempt:
            return False
        if row.consumed and row.assignment.revision != row.accepted.number:
            return False
    return True


def newest_number(row: PlacerRow) -> int:
    """pending.number when a text is pending, else accepted.number."""
    if row.pending is not None:
        return row.pending.number
    return row.accepted.number


def drop_mark(row: PlacerRow) -> PlacerRow:
    """Answer a copy of the row with the mark dropped: assignment None, consumed False, start_seen None, hold None.
    Then, only if a text is pending: accepted becomes that pending text, pending becomes None and attempt becomes 1.
    Every other field is kept."""
    if row.pending is not None:
        return row.model_copy(
            update={
                "assignment": None,
                "consumed": False,
                "start_seen": None,
                "hold": None,
                "accepted": row.pending,
                "pending": None,
                "attempt": 1,
            }
        )
    return row.model_copy(
        update={"assignment": None, "consumed": False, "start_seen": None, "hold": None}
    )


def run_numbers_differ(
    row: PlacerRow, assignment: Assignment, run: RunIdentity
) -> bool:
    """True when any of these differs: run.send_number from assignment.send_number; run.attempt from assignment.attempt;
    run.revision from assignment.revision; run.lease_number from assignment.lease_number. Else False."""
    return (
        run.send_number != assignment.send_number
        or run.attempt != assignment.attempt
        or run.revision != assignment.revision
        or (run.lease_number != assignment.lease_number)
    )


def run_names_differ(row: PlacerRow, assignment: Assignment, run: RunIdentity) -> bool:
    """True when any of these differs: run.line_key from row.line_key; run.grant_id from assignment.grant_id;
    run.text_digest from assignment.text_digest; run.assignment_digest from assignment.assignment_digest. Else False."""
    return (
        run.line_key != row.line_key
        or run.grant_id != assignment.grant_id
        or run.text_digest != assignment.text_digest
        or (run.assignment_digest != assignment.assignment_digest)
    )


def holder_lease_differs(
    row: PlacerRow, holder: str, lease_number: int
) -> Reason | None:
    """Answer Reason.STALE when lease_number differs from row.lease_number. Else answer Reason.WRONG_IDENTITY when holder differs from row.holder. Else None."""
    if lease_number != row.lease_number:
        return Reason.STALE
    if holder != row.holder:
        return Reason.WRONG_IDENTITY
    return None


def decided_for_new_lease(row: PlacerRow, slot: SlotReading) -> bool:
    """True when row.consumed is False, or slot is revoked, or slot is taken and row.start_seen is not None. Else False."""
    if not row.consumed:
        return True
    if slot is SlotReading.REVOKED:
        return True
    if slot is SlotReading.TAKEN and row.start_seen is not None:
        return True
    return False


def intents_for(
    row: PlacerRow, row_version: str, event: PlacerRowEvent, after: PlacerRow
) -> tuple[PlacerIntent, ...]:
    """The intents of one applied event. `row` is the given row, `after` the returned row. Two rows differ when `!=`.
    Build a tuple holding, each only when its own condition holds (several may hold at once), in this order:
    - PlacerIntent(kind=IntentKind.WRITE_ROW, row_version=row_version, accepted_number=row.accepted.number, send_number=row.send_number) when after differs from row.
    - PlacerIntent(kind=IntentKind.OPEN_PENDING, text_number=row.pending.number, text_digest=row.pending.digest) when row.pending is not None and after.accepted equals row.pending.
    - PlacerIntent(kind=IntentKind.NAME_HELD, first_held_at=after.hold.first_held_at, hold_reason=after.hold.reason) when after.hold is not None and after.hold differs from row.hold.
    - PlacerIntent(kind=IntentKind.REVOKE_SLOT, grant_id=row.assignment.grant_id) when event.kind is EventKind.REVOCATION_DUE and row.assignment is not None.
    No other intent."""
    intents: list[PlacerIntent] = []
    if after != row:
        intents.append(
            PlacerIntent(
                kind=IntentKind.WRITE_ROW,
                row_version=row_version,
                accepted_number=row.accepted.number,
                send_number=row.send_number,
            )
        )
    if row.pending is not None and after.accepted == row.pending:
        intents.append(
            PlacerIntent(
                kind=IntentKind.OPEN_PENDING,
                text_number=row.pending.number,
                text_digest=row.pending.digest,
            )
        )
    if after.hold is not None and after.hold != row.hold:
        intents.append(
            PlacerIntent(
                kind=IntentKind.NAME_HELD,
                first_held_at=after.hold.first_held_at,
                hold_reason=after.hold.reason,
            )
        )
    if event.kind is EventKind.REVOCATION_DUE and row.assignment is not None:
        intents.append(
            PlacerIntent(kind=IntentKind.REVOKE_SLOT, grant_id=row.assignment.grant_id)
        )
    return tuple(intents)


def on_lease_asked(
    row: PlacerRow, holder: str, lease: LeaseAnswer, slot: SlotReading
) -> PlacerStep:
    """A placer asks for the line.
    Checks, in order: phase must be open or leased, else WRONG_PHASE. lease is live: LEASE_HELD. not decided_for_new_lease(row, slot): UNDECIDED.
    Change (APPLIED): holder = the given holder, lease_number = row.lease_number + 1, phase leased. Everything else is kept."""
    if row.phase is not Phase.OPEN and row.phase is not Phase.LEASED:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    if lease is LeaseAnswer.LIVE:
        return PlacerStep(row=row, reason=Reason.LEASE_HELD)
    if not decided_for_new_lease(row, slot):
        return PlacerStep(row=row, reason=Reason.UNDECIDED)
    leased = row.model_copy(
        update={
            "holder": holder,
            "lease_number": row.lease_number + 1,
            "phase": Phase.LEASED,
        }
    )
    return PlacerStep(row=leased, reason=Reason.APPLIED)


def on_review_lease_asked(
    row: PlacerRow,
    provenance: Provenance,
    holder: str,
    lease: LeaseAnswer,
    run: RunIdentity,
    outcome: Outcome,
    slot: SlotReading,
) -> PlacerStep:
    """A lease on a line in review, only to apply a stored receipt.
    Checks, in order: provenance must be target_receipt, else NO_EVIDENCE. phase must be in_review, else WRONG_PHASE. lease is live: LEASE_HELD.
    a = row.assignment; when a is None answer reason NO_MARK. when row.consumed is False answer reason NO_GRANT. then when run_numbers_differ(row, a, run) answer STALE; then when run_names_differ(row, a, run) answer WRONG_IDENTITY.
    Then the slot must be revoked when outcome is refused, and taken when outcome is ok or failed, else NO_EVIDENCE.
    Change (APPLIED): holder = the given holder, lease_number + 1. Phase stays."""
    if provenance is not Provenance.TARGET_RECEIPT:
        return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    if row.phase is not Phase.IN_REVIEW:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    if lease is LeaseAnswer.LIVE:
        return PlacerStep(row=row, reason=Reason.LEASE_HELD)
    a = row.assignment
    if a is None:
        return PlacerStep(row=row, reason=Reason.NO_MARK)
    if not row.consumed:
        return PlacerStep(row=row, reason=Reason.NO_GRANT)
    if run_numbers_differ(row, a, run):
        return PlacerStep(row=row, reason=Reason.STALE)
    if run_names_differ(row, a, run):
        return PlacerStep(row=row, reason=Reason.WRONG_IDENTITY)
    if outcome is Outcome.REFUSED:
        if slot is not SlotReading.REVOKED:
            return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    elif slot is not SlotReading.TAKEN:
        return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    updated = row.model_copy(
        update={"holder": holder, "lease_number": row.lease_number + 1}
    )
    return PlacerStep(row=updated, reason=Reason.APPLIED)


def on_lease_renewed(row: PlacerRow, holder: str, lease_number: int) -> PlacerStep:
    """The lease was renewed (the expiry belongs to the store, so the row never changes).
    Checks, in order: phase must be leased, else WRONG_PHASE. holder_lease_differs(row, holder, lease_number) is not None: answer that reason.
    Otherwise NO_CHANGE."""
    if row.phase is not Phase.LEASED:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    differs = holder_lease_differs(row, holder, lease_number)
    if differs is not None:
        return PlacerStep(row=row, reason=differs)
    return PlacerStep(row=row, reason=Reason.NO_CHANGE)


def on_lease_lapsed(
    row: PlacerRow, holder: str, lease_number: int, at: datetime
) -> PlacerStep:
    """The lease ran out.
    Checks: holder_lease_differs(row, holder, lease_number) is not None: answer that reason.
    Change: when row.consumed is True, the phase is not done and not withdrawn, and row.hold is None: hold = Hold(first_held_at=at, reason=HoldReason.LEASE_LAPSED), APPLIED. Otherwise NO_CHANGE. Nothing else changes."""
    differs = holder_lease_differs(row, holder, lease_number)
    if differs is not None:
        return PlacerStep(row=row, reason=differs)
    if (
        row.consumed is True
        and row.phase is not Phase.DONE
        and (row.phase is not Phase.WITHDRAWN)
        and (row.hold is None)
    ):
        held = row.model_copy(
            update={"hold": Hold(first_held_at=at, reason=HoldReason.LEASE_LAPSED)}
        )
        return PlacerStep(row=held, reason=Reason.APPLIED)
    return PlacerStep(row=row, reason=Reason.NO_CHANGE)


def on_marked(
    row: PlacerRow,
    holder: str,
    lease_number: int,
    grant_id: str,
    assignment_digest: str,
) -> PlacerStep:
    """One write that assigns and marks, before the send.
    Checks, in order: phase must be leased, else WRONG_PHASE. an assignment already present: ALREADY_MARKED. holder_lease_differs(row, holder, lease_number) is not None: answer that reason.
    Change (APPLIED): send_number = row.send_number + 1; assignment = Assignment(grant_id=grant_id, lease_number=row.lease_number, attempt=row.attempt, revision=row.accepted.number, text_digest=row.accepted.digest, send_number=the new send_number, assignment_digest=assignment_digest); consumed False; start_seen None; hold None."""
    if row.phase is not Phase.LEASED:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    if row.assignment is not None:
        return PlacerStep(row=row, reason=Reason.ALREADY_MARKED)
    differs = holder_lease_differs(row, holder, lease_number)
    if differs is not None:
        return PlacerStep(row=row, reason=differs)
    new_send_number = row.send_number + 1
    marked = row.model_copy(
        update={
            "send_number": new_send_number,
            "assignment": Assignment(
                grant_id=grant_id,
                lease_number=row.lease_number,
                attempt=row.attempt,
                revision=row.accepted.number,
                text_digest=row.accepted.digest,
                send_number=new_send_number,
                assignment_digest=assignment_digest,
            ),
            "consumed": False,
            "start_seen": None,
            "hold": None,
        }
    )
    return PlacerStep(row=marked, reason=Reason.APPLIED)


def on_consume_asked(
    row: PlacerRow, holder: str, lease: LeaseAnswer, run: RunIdentity
) -> PlacerStep:
    """The launcher asks, once, for the authority to start. `holder` is the placer that sent.
    Checks, in order: phase must be leased, else WRONG_PHASE. a = row.assignment; when a is None answer reason NO_MARK.
    Then numbers, each giving STALE: run_numbers_differ(row, a, run); run.revision differs from row.accepted.number; run.lease_number differs from row.lease_number.
    Then names, each giving WRONG_IDENTITY: run_names_differ(row, a, run); run.text_digest differs from row.accepted.digest; holder differs from row.holder.
    Then row.consumed already True: ALREADY_CONSUMED. Then lease is ended: LEASE_ENDED.
    Change (APPLIED): consumed True, start_seen None, hold None."""
    if row.phase is not Phase.LEASED:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    a = row.assignment
    if a is None:
        return PlacerStep(row=row, reason=Reason.NO_MARK)
    if (
        run_numbers_differ(row, a, run)
        or run.revision != row.accepted.number
        or run.lease_number != row.lease_number
    ):
        return PlacerStep(row=row, reason=Reason.STALE)
    if (
        run_names_differ(row, a, run)
        or run.text_digest != row.accepted.digest
        or holder != row.holder
    ):
        return PlacerStep(row=row, reason=Reason.WRONG_IDENTITY)
    if row.consumed:
        return PlacerStep(row=row, reason=Reason.ALREADY_CONSUMED)
    if lease is LeaseAnswer.ENDED:
        return PlacerStep(row=row, reason=Reason.LEASE_ENDED)
    changed = row.model_copy(
        update={"consumed": True, "start_seen": None, "hold": None}
    )
    return PlacerStep(row=changed, reason=Reason.APPLIED)


def on_handed_back(row: PlacerRow, holder: str, lease_number: int) -> PlacerStep:
    """The holder gives an unmarked line back.
    Checks, in order: phase must be leased, else WRONG_PHASE. an assignment present: ALREADY_MARKED. holder_lease_differs(row, holder, lease_number) is not None: answer that reason.
    Change (APPLIED): phase open. holder is kept."""
    if row.phase is not Phase.LEASED:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    if row.assignment is not None:
        return PlacerStep(row=row, reason=Reason.ALREADY_MARKED)
    differs = holder_lease_differs(row, holder, lease_number)
    if differs is not None:
        return PlacerStep(row=row, reason=differs)
    returned = row.model_copy(update={"phase": Phase.OPEN})
    return PlacerStep(row=returned, reason=Reason.APPLIED)


def on_release_asked(
    row: PlacerRow, holder: str, lease_number: int, slot: SlotReading
) -> PlacerStep:
    """A successor drops an older mark.
    Checks, in order: phase must be leased, else WRONG_PHASE. a = row.assignment; when a is None answer reason NO_MARK. holder_lease_differs(row, holder, lease_number) is not None: answer that reason. row.consumed True and slot is not revoked: UNDECIDED.
    The mark is dropped only when it is older than the row, else MARK_CURRENT. Older means: a.lease_number < row.lease_number, or a.revision differs from row.accepted.number, or a.text_digest differs from row.accepted.digest, or a text is pending.
    Change (APPLIED): drop_mark(row). Phase stays leased."""
    if row.phase is not Phase.LEASED:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    a = row.assignment
    if a is None:
        return PlacerStep(row=row, reason=Reason.NO_MARK)
    differs = holder_lease_differs(row, holder, lease_number)
    if differs is not None:
        return PlacerStep(row=row, reason=differs)
    if row.consumed and slot is not SlotReading.REVOKED:
        return PlacerStep(row=row, reason=Reason.UNDECIDED)
    if not (
        a.lease_number < row.lease_number
        or a.revision != row.accepted.number
        or a.text_digest != row.accepted.digest
        or (row.pending is not None)
    ):
        return PlacerStep(row=row, reason=Reason.MARK_CURRENT)
    return PlacerStep(row=drop_mark(row), reason=Reason.APPLIED)


def on_reset_asked(row: PlacerRow, slot: SlotReading) -> PlacerStep:
    """A line in review is put back.
    Checks, in order: phase must be in_review, else WRONG_PHASE. a = row.assignment; when a is None answer reason NO_MARK. row.consumed True and slot is not revoked: UNDECIDED.
    Change (APPLIED): drop_mark(row) and in the same new row phase open when row.holder is None, else leased."""
    if row.phase is not Phase.IN_REVIEW:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    if row.assignment is None:
        return PlacerStep(row=row, reason=Reason.NO_MARK)
    if row.consumed and slot is not SlotReading.REVOKED:
        return PlacerStep(row=row, reason=Reason.UNDECIDED)
    dropped = drop_mark(row)
    phase = Phase.OPEN if row.holder is None else Phase.LEASED
    changed = dropped.model_copy(update={"phase": phase})
    return PlacerStep(row=changed, reason=Reason.APPLIED)


def on_read_absent(
    row: PlacerRow, provenance: Provenance, holder: str, lease_number: int, at: datetime
) -> PlacerStep:
    """The bounded reads of the target ran out with no answer.
    Checks, in order: provenance must be target_reading, else NO_EVIDENCE. phase must be leased, else WRONG_PHASE. a = row.assignment; when a is None answer reason NO_MARK. holder_lease_differs(row, holder, lease_number) is not None: answer that reason.
    Change (APPLIED): phase in_review; assignment and consumed are kept. The hold changes only when row.consumed is True: with no hold it becomes Hold(first_held_at=at, reason=HoldReason.READ_ABSENT); a hold with reason lease_lapsed takes reason read_absent and keeps its first_held_at; any other hold is kept."""
    if provenance is not Provenance.TARGET_READING:
        return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    if row.phase is not Phase.LEASED:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    if row.assignment is None:
        return PlacerStep(row=row, reason=Reason.NO_MARK)
    differs = holder_lease_differs(row, holder, lease_number)
    if differs is not None:
        return PlacerStep(row=row, reason=differs)
    if not row.consumed:
        changed = row.model_copy(update={"phase": Phase.IN_REVIEW})
        return PlacerStep(row=changed, reason=Reason.APPLIED)
    if row.hold is None:
        hold = Hold(first_held_at=at, reason=HoldReason.READ_ABSENT)
        changed = row.model_copy(update={"phase": Phase.IN_REVIEW, "hold": hold})
        return PlacerStep(row=changed, reason=Reason.APPLIED)
    if row.hold.reason is HoldReason.LEASE_LAPSED:
        hold = row.hold.model_copy(update={"reason": HoldReason.READ_ABSENT})
        changed = row.model_copy(update={"phase": Phase.IN_REVIEW, "hold": hold})
        return PlacerStep(row=changed, reason=Reason.APPLIED)
    changed = row.model_copy(update={"phase": Phase.IN_REVIEW})
    return PlacerStep(row=changed, reason=Reason.APPLIED)


def on_seen_running(
    row: PlacerRow, provenance: Provenance, run: RunIdentity, at: datetime
) -> PlacerStep:
    """A positive reading of the target, or a witnessed claim. It never ends a run.
    Checks, in order: provenance must be target_reading or target_receipt, else NO_EVIDENCE. phase done or withdrawn: WRONG_PHASE. a = row.assignment; when a is None answer reason NO_MARK. when row.consumed is False answer reason NO_GRANT. then when run_numbers_differ(row, a, run) answer STALE; then when run_names_differ(row, a, run) answer WRONG_IDENTITY.
    Change: with no start_seen: start_seen = StartSeen(seen_at=at, provenance=provenance), APPLIED. With one: NO_CHANGE."""
    if provenance not in (Provenance.TARGET_READING, Provenance.TARGET_RECEIPT):
        return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    if row.phase in (Phase.DONE, Phase.WITHDRAWN):
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    a = row.assignment
    if a is None:
        return PlacerStep(row=row, reason=Reason.NO_MARK)
    if not row.consumed:
        return PlacerStep(row=row, reason=Reason.NO_GRANT)
    if run_numbers_differ(row, a, run):
        return PlacerStep(row=row, reason=Reason.STALE)
    if run_names_differ(row, a, run):
        return PlacerStep(row=row, reason=Reason.WRONG_IDENTITY)
    if row.start_seen is not None:
        return PlacerStep(row=row, reason=Reason.NO_CHANGE)
    changed = row.model_copy(
        update={"start_seen": StartSeen(seen_at=at, provenance=provenance)}
    )
    return PlacerStep(row=changed, reason=Reason.APPLIED)


def on_receipt_read(
    row: PlacerRow,
    provenance: Provenance,
    holder: str,
    lease_number: int,
    lease: LeaseAnswer,
    run: RunIdentity,
    outcome: Outcome,
    slot: SlotReading,
    at: datetime,
) -> PlacerStep:
    """The holder settles the line from the target's receipt.
    Checks, in order: provenance must be target_receipt, else NO_EVIDENCE. phase must be leased or in_review, else WRONG_PHASE. a = row.assignment; when a is None answer reason NO_MARK. when row.consumed is False answer reason NO_GRANT. then when run_numbers_differ(row, a, run) answer STALE; then when run_names_differ(row, a, run) answer WRONG_IDENTITY.
    Then holder_lease_differs(row, holder, lease_number) is not None: answer that reason. Then lease is ended: LEASE_ENDED. Then the slot must be revoked when outcome is refused, and taken when outcome is ok or failed, else NO_EVIDENCE.
    Change, the FIRST case that applies:
    1. a text is pending (whatever the outcome): drop_mark(row), and in the same new row phase open and holder None.
    2. outcome ok: phase done, hold None. Everything else is kept.
    3. outcome failed and row.attempt < row.attempts_allowed: drop_mark(row), and in the same new row attempt = row.attempt + 1. Phase is kept.
    4. outcome failed otherwise: phase in_review; assignment and consumed are kept. With no hold it becomes Hold(first_held_at=at, reason=HoldReason.ATTEMPTS_USED); a hold with reason lease_lapsed takes attempts_used and keeps its first_held_at; any other hold is kept.
    5. outcome refused: drop_mark(row). Phase and attempt are kept.
    When the resulting row equals the given row the reason is NO_CHANGE (and the given row is answered), else APPLIED."""
    if provenance is not Provenance.TARGET_RECEIPT:
        return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    if row.phase is not Phase.LEASED and row.phase is not Phase.IN_REVIEW:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    a = row.assignment
    if a is None:
        return PlacerStep(row=row, reason=Reason.NO_MARK)
    if not row.consumed:
        return PlacerStep(row=row, reason=Reason.NO_GRANT)
    if run_numbers_differ(row, a, run):
        return PlacerStep(row=row, reason=Reason.STALE)
    if run_names_differ(row, a, run):
        return PlacerStep(row=row, reason=Reason.WRONG_IDENTITY)
    diff = holder_lease_differs(row, holder, lease_number)
    if diff is not None:
        return PlacerStep(row=row, reason=diff)
    if lease is LeaseAnswer.ENDED:
        return PlacerStep(row=row, reason=Reason.LEASE_ENDED)
    if outcome is Outcome.REFUSED:
        if slot is not SlotReading.REVOKED:
            return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    elif slot is not SlotReading.TAKEN:
        return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    if row.pending is not None:
        new_row = drop_mark(row).model_copy(
            update={"phase": Phase.OPEN, "holder": None}
        )
    elif outcome is Outcome.OK:
        new_row = row.model_copy(update={"phase": Phase.DONE, "hold": None})
    elif outcome is Outcome.FAILED and row.attempt < row.attempts_allowed:
        new_row = drop_mark(row).model_copy(update={"attempt": row.attempt + 1})
    elif outcome is Outcome.FAILED:
        if row.hold is None:
            new_hold: Hold | None = Hold(
                first_held_at=at, reason=HoldReason.ATTEMPTS_USED
            )
        elif row.hold.reason is HoldReason.LEASE_LAPSED:
            new_hold = Hold(
                first_held_at=row.hold.first_held_at, reason=HoldReason.ATTEMPTS_USED
            )
        else:
            new_hold = row.hold
        new_row = row.model_copy(update={"phase": Phase.IN_REVIEW, "hold": new_hold})
    else:
        new_row = drop_mark(row)
    if new_row == row:
        return PlacerStep(row=row, reason=Reason.NO_CHANGE)
    return PlacerStep(row=new_row, reason=Reason.APPLIED)


def on_slot_revoked(
    row: PlacerRow, provenance: Provenance, run: RunIdentity
) -> PlacerStep:
    """The target answered that the slot is revoked.
    Checks, in order: provenance must be target_reading or target_receipt, else NO_EVIDENCE. a = row.assignment; when a is None answer reason NO_MARK. when row.consumed is False answer reason NO_GRANT. then when run_numbers_differ(row, a, run) answer STALE; then when run_names_differ(row, a, run) answer WRONG_IDENTITY.
    Otherwise NO_CHANGE."""
    if (
        provenance is not Provenance.TARGET_READING
        and provenance is not Provenance.TARGET_RECEIPT
    ):
        return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    a = row.assignment
    if a is None:
        return PlacerStep(row=row, reason=Reason.NO_MARK)
    if row.consumed is False:
        return PlacerStep(row=row, reason=Reason.NO_GRANT)
    if run_numbers_differ(row, a, run):
        return PlacerStep(row=row, reason=Reason.STALE)
    if run_names_differ(row, a, run):
        return PlacerStep(row=row, reason=Reason.WRONG_IDENTITY)
    return PlacerStep(row=row, reason=Reason.NO_CHANGE)


def on_revocation_due(
    row: PlacerRow, cause: RevocationCause, lease: LeaseAnswer
) -> PlacerStep:
    """Somebody asks that the target's slot be revoked.
    Checks, in order: phase done or withdrawn: WRONG_PHASE. a = row.assignment; when a is None answer reason NO_MARK. when row.consumed is False answer reason NO_GRANT. cause is successor and lease is live: LEASE_HELD.
    Otherwise the row unchanged with reason APPLIED."""
    if row.phase is Phase.DONE or row.phase is Phase.WITHDRAWN:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    if row.assignment is None:
        return PlacerStep(row=row, reason=Reason.NO_MARK)
    if not row.consumed:
        return PlacerStep(row=row, reason=Reason.NO_GRANT)
    if cause is RevocationCause.SUCCESSOR and lease is LeaseAnswer.LIVE:
        return PlacerStep(row=row, reason=Reason.LEASE_HELD)
    return PlacerStep(row=row, reason=Reason.APPLIED)


def on_target_unreadable(row: PlacerRow) -> PlacerStep:
    """The target could not be read. The row never changes: NO_CHANGE."""
    return PlacerStep(row=row, reason=Reason.NO_CHANGE)


def on_text_accepted(row: PlacerRow, text: TextRevision) -> PlacerStep:
    """A new accepted text for the line.
    Checks, in order: phase done: WRONG_PHASE. text.number not greater than newest_number(row): STALE.
    Change (APPLIED): when row.consumed is True: pending = text (replacing an earlier pending one). Otherwise accepted = text and pending None. Nothing else changes."""
    if row.phase is Phase.DONE:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    if text.number <= newest_number(row):
        return PlacerStep(row=row, reason=Reason.STALE)
    if row.consumed:
        updated = row.model_copy(update={"pending": text})
    else:
        updated = row.model_copy(update={"accepted": text, "pending": None})
    return PlacerStep(row=updated, reason=Reason.APPLIED)


def on_text_rejected(row: PlacerRow, text: TextRevision) -> PlacerStep:
    """An incoming text was not accepted. It writes nothing: NO_CHANGE."""
    return PlacerStep(row=row, reason=Reason.NO_CHANGE)


def on_text_derived(
    row: PlacerRow, source_number: int, text: TextRevision
) -> PlacerStep:
    """A text made from an earlier one, for example a repair. source_number names the revision it was made from.
    Checks, in order: phase done: WRONG_PHASE. source_number not equal to newest_number(row): STALE. text.number not greater than newest_number(row): STALE.
    Change (APPLIED): when row.consumed is True: pending = text. Otherwise accepted = text and pending None. Nothing else changes."""
    if row.phase is Phase.DONE:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    if source_number != newest_number(row):
        return PlacerStep(row=row, reason=Reason.STALE)
    if text.number <= newest_number(row):
        return PlacerStep(row=row, reason=Reason.STALE)
    if row.consumed:
        changed = row.model_copy(update={"pending": text})
    else:
        changed = row.model_copy(update={"accepted": text, "pending": None})
    return PlacerStep(row=changed, reason=Reason.APPLIED)


def on_verdict(
    row: PlacerRow,
    verdict: Verdict,
    read_revision: int,
    read_send_number: int,
    text: TextRevision | None,
) -> PlacerStep:
    """A verdict made from an earlier reading of the line.
    Checks, in order:
    1. the phase must fit the verdict, else WRONG_PHASE: complete and refuse fit open and leased; withdraw and replace fit open, leased and in_review; reopen fits done, withdrawn and in_review.
    2. an assignment present: ALREADY_MARKED.
    3. read_revision not equal to newest_number(row), or read_send_number not equal to row.send_number: STALE.
    4. verdict complete: NO_EVIDENCE (only a receipt completes a line).
    5. verdict replace: text is None: INVALID_EVENT; text.number not greater than newest_number(row): STALE.
    Change (APPLIED): refuse: phase in_review. withdraw: phase withdrawn, holder None. replace: accepted = text, pending None. reopen: phase open, holder None; and when row.exit_recorded is True, also attempt = row.attempt + 1 and exit_recorded False (the exit proved a start of that attempt is over, so the same work is a new attempt). When row.exit_recorded is False, attempt stays."""
    if verdict is Verdict.COMPLETE or verdict is Verdict.REFUSE:
        if row.phase is not Phase.OPEN and row.phase is not Phase.LEASED:
            return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    elif verdict is Verdict.WITHDRAW or verdict is Verdict.REPLACE:
        if (
            row.phase is not Phase.OPEN
            and row.phase is not Phase.LEASED
            and (row.phase is not Phase.IN_REVIEW)
        ):
            return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    elif verdict is Verdict.REOPEN and (
        row.phase is not Phase.DONE
        and row.phase is not Phase.WITHDRAWN
        and (row.phase is not Phase.IN_REVIEW)
    ):
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    if row.assignment is not None:
        return PlacerStep(row=row, reason=Reason.ALREADY_MARKED)
    if read_revision != newest_number(row) or read_send_number != row.send_number:
        return PlacerStep(row=row, reason=Reason.STALE)
    if verdict is Verdict.COMPLETE:
        return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    if verdict is Verdict.REPLACE:
        if text is None:
            return PlacerStep(row=row, reason=Reason.INVALID_EVENT)
        if text.number <= newest_number(row):
            return PlacerStep(row=row, reason=Reason.STALE)
        changed = row.model_copy(update={"accepted": text, "pending": None})
        return PlacerStep(row=changed, reason=Reason.APPLIED)
    if verdict is Verdict.REFUSE:
        changed = row.model_copy(update={"phase": Phase.IN_REVIEW})
        return PlacerStep(row=changed, reason=Reason.APPLIED)
    if verdict is Verdict.WITHDRAW:
        changed = row.model_copy(update={"phase": Phase.WITHDRAWN, "holder": None})
        return PlacerStep(row=changed, reason=Reason.APPLIED)
    if row.exit_recorded:
        changed = row.model_copy(
            update={
                "phase": Phase.OPEN,
                "holder": None,
                "attempt": row.attempt + 1,
                "exit_recorded": False,
            }
        )
    else:
        changed = row.model_copy(update={"phase": Phase.OPEN, "holder": None})
    return PlacerStep(row=changed, reason=Reason.APPLIED)


def on_audited_exit(
    row: PlacerRow,
    provenance: Provenance,
    run: RunIdentity,
    slot: SlotReading,
    no_process: bool,
) -> PlacerStep:
    """A person records that a run died with its slot taken.
    Checks, in order: provenance must be target_reading, else NO_EVIDENCE. phase done: WRONG_PHASE. a = row.assignment; when a is None answer reason NO_MARK. when row.consumed is False answer reason NO_GRANT. then when run_numbers_differ(row, a, run) answer STALE; then when run_names_differ(row, a, run) answer WRONG_IDENTITY.
    Then slot not taken, or no_process False: NO_EVIDENCE.
    Change (APPLIED): drop_mark(row), and in the same new row phase in_review, holder None, and exit_recorded True when the given row had no pending text (row.pending is None), else exit_recorded False (the waiting text that the exit opens is new work)."""
    if provenance is not Provenance.TARGET_READING:
        return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    if row.phase is Phase.DONE:
        return PlacerStep(row=row, reason=Reason.WRONG_PHASE)
    a = row.assignment
    if a is None:
        return PlacerStep(row=row, reason=Reason.NO_MARK)
    if not row.consumed:
        return PlacerStep(row=row, reason=Reason.NO_GRANT)
    if run_numbers_differ(row, a, run):
        return PlacerStep(row=row, reason=Reason.STALE)
    if run_names_differ(row, a, run):
        return PlacerStep(row=row, reason=Reason.WRONG_IDENTITY)
    if slot is not SlotReading.TAKEN or not no_process:
        return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)
    dropped = drop_mark(row)
    changed = dropped.model_copy(
        update={
            "phase": Phase.IN_REVIEW,
            "holder": None,
            "exit_recorded": row.pending is None,
        }
    )
    return PlacerStep(row=changed, reason=Reason.APPLIED)


def on_wrapper_answered(
    row: PlacerRow, provenance: Provenance, run: RunIdentity
) -> PlacerStep:
    """An answer of the wrapper is never evidence: whatever it reports, NO_EVIDENCE."""
    return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)


def on_placement_verdict(
    row: PlacerRow, provenance: Provenance, run: RunIdentity
) -> PlacerStep:
    """A verdict of the placement is never evidence: whatever it reports, NO_EVIDENCE."""
    return PlacerStep(row=row, reason=Reason.NO_EVIDENCE)


def first_missing_field(facts: AssignmentFacts | None) -> AssignmentField | None:
    """Return the first missing field, in order: repository, commit, brief_digest, ticket, arm, criteria, host.
    When facts is None every field is missing, so answer AssignmentField.REPOSITORY; else a field is missing
    when its value is None, an empty string, or an empty tuple. When none is missing answer None.
    ATTEMPT is never answered here."""
    if facts is None:
        return AssignmentField.REPOSITORY
    for field in (
        AssignmentField.REPOSITORY,
        AssignmentField.COMMIT,
        AssignmentField.BRIEF_DIGEST,
        AssignmentField.TICKET,
        AssignmentField.ARM,
        AssignmentField.CRITERIA,
        AssignmentField.HOST,
    ):
        value = getattr(facts, field.value)
        if value is None or value == "" or value == ():
            return field
    return None


def field_answer(
    kept: AssignmentFacts | None,
    given: AssignmentFacts | None,
    attempt_differs: bool,
    reason: Reason,
) -> tuple[Reason, AssignmentField | None]:
    """Answer from kept, given, attempt_differs, and the event's reason. Checks, in order: reason is STALE: (reason, ATTEMPT when attempt_differs else None); kept is None: (reason, None); reason is none of APPLIED, NO_CHANGE, ALREADY_CONSUMED, LEASE_ENDED, WRONG_IDENTITY: (reason, None); first_missing_field(given) is not None: (INVALID_EVENT, that field); go through repository, commit, brief_digest, ticket, arm, criteria, host in exactly that order, at the first where given differs from kept: (WRONG_IDENTITY, that AssignmentField); otherwise: (reason, None)."""
    if reason is Reason.STALE:
        return (reason, AssignmentField.ATTEMPT if attempt_differs else None)
    if kept is None:
        return (reason, None)
    if reason not in (
        Reason.APPLIED,
        Reason.NO_CHANGE,
        Reason.ALREADY_CONSUMED,
        Reason.LEASE_ENDED,
        Reason.WRONG_IDENTITY,
    ):
        return (reason, None)
    missing = first_missing_field(given)
    if missing is not None:
        return (Reason.INVALID_EVENT, missing)
    for field in (
        AssignmentField.REPOSITORY,
        AssignmentField.COMMIT,
        AssignmentField.BRIEF_DIGEST,
        AssignmentField.TICKET,
        AssignmentField.ARM,
        AssignmentField.CRITERIA,
        AssignmentField.HOST,
    ):
        if getattr(given, field.value) != getattr(kept, field.value):
            return (Reason.WRONG_IDENTITY, field)
    return (reason, None)
