# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One event about a placed unit in, its stored row and new state out (OMN-28431).

The row is keyed by the unit key (``work_unit_id``). A planned unit with no row writes
the row ``sent`` and returns that state carrying the unit command; the runtime stores
both together before it publishes, and node_lab_fill_orchestrator sends the command.
A planned unit that has a row returns nothing, in this process or the next. A refusal
writes ``refused``; a receipt or failure ends a ``sent`` row as ``finished``,
``failed`` or ``refused``. No state says a unit started: the serve process publishes
nothing when it takes one. Units other callers place on the same work unit topics have
no row here and change nothing.
"""

from __future__ import annotations

from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)
from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_lab_fill_work_unit import ModelLabFillUnitState
from omnimarket.models.model_lab_work_unit import ModelLabWorkUnitRequest

from ..state_codec import ModelLabFillUnitRow, UnitState, stage_row


class ModelLabFillUnitEvent(BaseModel):
    """The fields of a planned or refused event, a unit receipt or a failure."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    work_unit_id: str = ""
    lane: str = ""
    ticket: str = ""
    command: ModelLabWorkUnitRequest | None = None
    host: str | None = None
    status: str | None = None
    exit_code: int | None = None
    error_message: str | None = None
    refused_reason: str | None = None

    @property
    def plan_unit_key(self) -> str:
        """The row key the runtime reads before it calls the handler."""
        return self.work_unit_id


def _ended_state(event: ModelLabFillUnitEvent) -> UnitState:
    if event.status == "refused":
        return "refused"
    if event.status == "completed" and event.exit_code == 0:
        return "finished"
    return "failed"


def next_row(
    row: ModelLabFillUnitRow | None, event: ModelLabFillUnitEvent
) -> ModelLabFillUnitRow | None:
    """The row this event leaves, or None when it changes nothing."""
    if event.command is not None:
        if row is not None:
            return None
        return ModelLabFillUnitRow(
            plan_unit_key=event.work_unit_id,
            lane=event.command.lane,
            ticket=event.ticket,
            host=event.command.target_host,
            revision=event.command.commit_sha,
            state="sent",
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
    if row is None or row.state != "sent":
        return None
    return row.model_copy(
        update={
            "state": _ended_state(event),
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
