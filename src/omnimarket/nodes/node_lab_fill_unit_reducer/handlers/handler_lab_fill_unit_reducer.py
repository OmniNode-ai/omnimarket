# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One event about a placed unit in, the unit's state out (OMN-28431).

A pure fold over one event: ``sent`` when the orchestrator says it sent the unit,
``finished`` for a command that exited zero, ``refused`` with its reason when the
orchestrator or the host refused it, ``failed`` for everything else. No state says a
unit started: the serve process publishes nothing when it takes one. Units other
callers place on the same work unit topics are not this node's and fold to nothing.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

_OWN_UNIT_PREFIX = "lf-"

UnitState = Literal["sent", "finished", "failed", "refused"]


class ModelLabFillUnitEvent(BaseModel):
    """The fields of a dispatched or refused event, a unit receipt or a failure."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    work_unit_id: str = ""
    lane: str = ""
    dispatched_to: str | None = None
    host: str | None = None
    status: str | None = None
    exit_code: int | None = None
    error_message: str | None = None
    refused_reason: str | None = None


class ModelLabFillUnitState(BaseModel):
    """The state one event leaves a unit in."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    work_unit_id: str
    lane: str
    host: str
    state: UnitState
    exit_code: int | None = None
    detail: str = ""


class HandlerLabFillUnitReducer:
    """REDUCER handler: delta(event) -> the unit's new state."""

    def handle(self, request: ModelLabFillUnitEvent) -> ModelLabFillUnitState | None:
        if not request.work_unit_id.startswith(_OWN_UNIT_PREFIX):
            return None
        state: UnitState
        if request.dispatched_to is not None:
            state = "sent"
        elif request.refused_reason is not None or request.status == "refused":
            state = "refused"
        elif request.status == "completed" and request.exit_code == 0:
            state = "finished"
        else:
            state = "failed"
        return ModelLabFillUnitState(
            work_unit_id=request.work_unit_id,
            lane=request.lane,
            host=request.dispatched_to or request.host or "",
            state=state,
            exit_code=request.exit_code,
            detail=request.refused_reason
            or request.error_message
            or request.status
            or "",
        )


__all__: list[str] = [
    "HandlerLabFillUnitReducer",
    "ModelLabFillUnitEvent",
    "ModelLabFillUnitState",
]
