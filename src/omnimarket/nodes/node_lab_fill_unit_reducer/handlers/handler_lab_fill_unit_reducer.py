# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One event about a placed unit in, its stored row and new state out (OMN-28431).

The row is keyed by the unit key (``work_unit_id``). A planned unit with no row writes
the row ``sent`` and returns that state carrying the unit command; the runtime stores
both together before it publishes, and node_lab_fill_orchestrator sends the command.
A planned unit that has a row returns nothing, in this process or the next. A refusal
writes ``refused``; a taken event makes a ``sent`` row ``taken``; a receipt or failure
ends a ``sent`` or ``taken`` row as ``finished``, ``failed`` or ``refused``. A check-due
event starts the wait on its first tick and ends it ``not_taken`` once the limit has
passed; the state ``not_taken`` is never changed, and a late receipt or failure is named
in the row's detail. Units other callers place on the same work unit topics have
no row here and change nothing. An answer moves a row only from the row's host and for
its request; the host's refusal of that request ends a ``sent`` or ``taken`` row. A
success or failure ends a row only when it names the stored unit id, lane, repository,
commit, target host, executing host and request digest; any other leaves it open and is
named in its detail. A row that lacks one of these stays open: nothing fills it in.
"""

from __future__ import annotations

from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)

from omnimarket.models.model_lab_fill_work_unit import ModelLabFillUnitState
from omnimarket.models.model_lab_work_unit import (
    ModelLabWorkUnitRequest,
    request_digest,
)

from ..models import ModelLabFillUnitEvent
from ..state_codec import ModelLabFillUnitRow, UnitState, stage_row


# The five functions below are generated: function generation loop run
# e2a4ade1-c897-48a2-bd20-7b4f47725197, only reformatted. Change the contract, not them.
def over_limit(waiting_since: int, now: int, limit: int) -> bool:
    if waiting_since < 0:
        return False
    return now - waiting_since >= limit


def state_after_tick(state: str, waiting_since: int, now: int, limit: int) -> str:
    if state != "sent":
        return state
    if over_limit(waiting_since, now, limit):
        return "not_taken"
    return state


def waiting_since_after_tick(state: str, waiting_since: int, now: int) -> int:
    if state == "sent" and waiting_since < 0:
        return now
    return waiting_since


def state_after_taken(state: str) -> str:
    if state == "sent":
        return "taken"
    return state


def state_after_result(state: str, result: str) -> str:
    if state in ("sent", "taken"):
        return result
    return state


def _ended_state(event: ModelLabFillUnitEvent) -> UnitState:
    if event.status == "refused":
        return "refused"
    if event.status == "completed" and event.exit_code == 0:
        return "finished"
    return "failed"


def _late_result_note(event: ModelLabFillUnitEvent) -> str:
    """What a not_taken row says about a result that came after all: a worker ran it."""
    note = f"a result arrived after not_taken: {_ended_state(event)}"
    if event.exit_code is not None:
        note += f", exit code {event.exit_code}"
    if event.error_message:
        note += f": {event.error_message}"
    return note


def _later_assignment(
    row: ModelLabFillUnitRow, command: ModelLabWorkUnitRequest
) -> ModelLabFillUnitRow | None:
    """A later plan for a stored unit changes no assignment (OMN-28560).

    It is compared after the stored host is put in: another host is the same
    request and changes nothing, any other difference is named as refused.
    """
    if not row.request_digest:
        return None
    stored_host = command.model_copy(update={"target_host": row.host})
    if request_digest(stored_host) == row.request_digest:
        return None
    note = "refused: a later plan gave this unit another request"
    if note == row.detail:
        return None
    return row.model_copy(update={"detail": note})


def _answers_the_row(row: ModelLabFillUnitRow, event: ModelLabFillUnitEvent) -> bool:
    """A taken record from the row's host about the row's request (OMN-28560).

    A first take from a host that names no digest counts; every other answer names it.
    """
    if event.taken_by != row.host:
        return False
    if event.request_digest:
        return event.request_digest == row.request_digest
    return not event.answer


def _not_of_the_row(
    row: ModelLabFillUnitRow, event: ModelLabFillUnitEvent
) -> list[str]:
    """The identity fields of a success or failure that are not the stored assignment's.

    A field matches only when both sides name it and the names are equal (OMN-28560).
    """
    pairs = (
        ("lane", event.lane, row.lane),
        ("repo", event.repo, row.repo),
        ("commit", event.commit_sha, row.revision),
        ("target_host", event.target_host, row.host),
        ("executing_host", event.host, row.host),
        ("request_digest", event.request_digest, row.request_digest),
    )
    return [name for name, said, stored in pairs if not said or said != stored]


def _open_note(
    row: ModelLabFillUnitRow, missing: list[str]
) -> ModelLabFillUnitRow | None:
    """A row left open names what a result it did not take failed to match."""
    note = f"open: a result does not match this row: {', '.join(missing)}"
    if row.state == "not_taken":
        note = f"a result arrived after not_taken that does not match: {', '.join(missing)}"
    if note == row.detail:
        return None
    return row.model_copy(update={"detail": note})


def next_row(
    row: ModelLabFillUnitRow | None, event: ModelLabFillUnitEvent
) -> ModelLabFillUnitRow | None:
    """The row this event leaves, or None when it changes nothing."""
    if event.command is not None:
        if row is not None:
            return _later_assignment(row, event.command)
        return ModelLabFillUnitRow(
            plan_unit_key=event.work_unit_id,
            lane=event.command.lane,
            ticket=event.ticket,
            host=event.command.target_host,
            repo=event.command.repo,
            revision=event.command.commit_sha,
            state="sent",
            request_digest=request_digest(event.command),
        )
    if event.refused_reason is not None:
        if row is not None:
            return None
        return ModelLabFillUnitRow(
            plan_unit_key=event.work_unit_id,
            lane=event.lane,
            ticket=event.ticket,
            host=event.host or "",
            state="refused",
            detail=event.refused_reason,
        )
    if row is None:
        return None
    if event.tick_now is not None and event.limit_seconds is not None:
        since = waiting_since_after_tick(row.state, row.waiting_since, event.tick_now)
        state = state_after_tick(row.state, since, event.tick_now, event.limit_seconds)
        if (state, since) == (row.state, row.waiting_since):
            return None
        return row.model_copy(update={"state": state, "waiting_since": since})
    if event.taken_by is not None:
        if not _answers_the_row(row, event):
            return None
        if event.answer == "other_request":
            if row.state not in ("sent", "taken"):
                return None
            detail = "refused: the host holds this unit id for another request"
            return row.model_copy(update={"state": "refused", "detail": detail})
        state = state_after_taken(row.state)
        if event.answer == "outcome_unknown" and state == "taken":
            state = "outcome_unknown"
        if state == row.state:
            return None
        return row.model_copy(update={"state": state})
    if row.state in ("finished", "failed", "refused"):
        return None
    missing = _not_of_the_row(row, event)
    if missing:
        return _open_note(row, missing)
    if row.state == "not_taken":
        note = _late_result_note(event)
        if note == row.detail:
            return None
        return row.model_copy(update={"detail": note})
    open_state = "taken" if row.state == "outcome_unknown" else row.state
    state = state_after_result(open_state, _ended_state(event))
    if state == row.state:
        return None
    return row.model_copy(
        update={
            "state": state,
            "exit_code": event.exit_code,
            "detail": event.error_message or event.status or "",
        }
    )


class HandlerLabFillUnitReducer:
    """REDUCER handler: delta(stored row, event) -> the unit's new state."""

    def handle(self, request: ModelLabFillUnitEvent) -> ModelLabFillUnitState | None:
        key = request.plan_unit_key
        rows = CONTEXTVAR_STATE_IO_ROWS.get()
        if rows is None:
            raise RuntimeError("state_io rows are not bound for this dispatch")
        payload_json = rows.get(key, (None, 0))[0]
        row = (
            None
            if payload_json is None
            else ModelLabFillUnitRow.model_validate_json(payload_json)
        )
        new_row = next_row(row, request)
        if new_row is None:
            return None
        stage_row(new_row)
        if row is not None and new_row.state == row.state:
            return None  # the wait started: the row is stored, the state is not new
        return ModelLabFillUnitState(
            work_unit_id=new_row.plan_unit_key,
            lane=new_row.lane,
            ticket=new_row.ticket,
            host=new_row.host,
            state=new_row.state,
            exit_code=new_row.exit_code,
            detail=new_row.detail,
            command=request.command,
        )


__all__: list[str] = [
    "HandlerLabFillUnitReducer",
    "ModelLabFillUnitEvent",
    "next_row",
]
