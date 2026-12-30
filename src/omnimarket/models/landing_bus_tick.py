# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing tick on the bus: its request, its lease and state records and its terminal events (OMN-19998).

One tick is asked for by a request on the bus and served by whichever host takes the tick's lease. The
lease table and the controller state are records on the bus that every host folds the same way, so no
host holds a file another host needs. These models are shared: the request publisher, the serving node
and any reader of the terminal events take them from here.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.landing_decision import (
    EnumLandingActionKind,
    ModelLandingControllerState,
)
from omnimarket.models.lease_receipt.model_lease_table import ModelLeaseTable

SCOPE_PATTERN = r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"


class EnumBusTickStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    # another host holds the tick's lease: this host does nothing and publishes nothing
    LEASE_HELD = "lease_held"
    # the lease could not be taken for another reason (a lost race, a refused command)
    LEASE_REFUSED = "lease_refused"


class EnumBusTickFailureReason(StrEnum):
    FACTS_MISSING = "facts_missing"
    FACTS_STALE = "facts_stale"
    # the newest facts are the ones the last tick decided: the state on the bus is already past them
    FACTS_ALREADY_DECIDED = "facts_already_decided"
    DECISION_RAISED = "decision_raised"
    STATE_TOO_LARGE = "state_too_large"
    STATE_FENCED = "state_fenced"


class EnumBusTickStateSource(StrEnum):
    # the newest state record on the bus
    PROJECTION = "projection"
    # no state record yet: the state the facts record carries starts the chain
    CARRIED = "carried"


class ModelLandingBusTickRequest(BaseModel):
    """One request for one landing tick of one scope (a repository)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    scope: str = Field(..., pattern=SCOPE_PATTERN)
    requested_at: datetime
    requested_by: str = Field(..., min_length=1, max_length=120)


class ModelLandingTickLeaseRecord(BaseModel):
    """One written lease table. ``prev_offset`` is the offset of the record it was computed from.

    Of the records that name one ``prev_offset`` the first in the log is the write that happened; every
    later one lost the compare and swap. -1 names no earlier record.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    record_id: str = Field(..., min_length=1)
    writer: str = Field(..., min_length=1)
    prev_offset: int = Field(..., ge=-1)
    table: ModelLeaseTable


class ModelLandingTickStateRecord(BaseModel):
    """The controller state one tick left, written under the tick's lease epoch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope: str = Field(..., pattern=SCOPE_PATTERN)
    sequence: int = Field(..., ge=1, description="The count of ticks in this chain.")
    epoch: int = Field(..., ge=1, description="The lease epoch the tick ran under.")
    holder_run: str = Field(..., min_length=1)
    host: str = Field(..., min_length=1)
    recorded_at: datetime
    request_correlation_id: UUID
    facts_correlation_id: UUID
    state: ModelLandingControllerState
    draft_taken: tuple[str, ...] = Field(
        default=(),
        exclude_if=lambda value: not value,
        description=(
            "The draft steps a node has taken, as repo#n@head:step (OMN-27838). One of these is never handed "
            "over again; an entry goes when its pull request moves to another head."
        ),
    )


class ModelLandingBusTickAction(BaseModel):
    """One action of the tick's decision, as the controller's decision log holds it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EnumLandingActionKind
    subject: str


class ModelLandingBusTickCompletedEvent(BaseModel):
    """One served tick: who served it, under which epoch, from which facts and state, and what it decided."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    scope: str
    host: str
    holder_run: str
    epoch: int = Field(..., ge=1)
    sequence: int = Field(..., ge=1)
    mode: str
    facts_tick: int
    facts_correlation_id: UUID
    facts_observed_at: datetime
    state_source: EnumBusTickStateSource
    state_sequence_read: int | None = None
    actions: tuple[ModelLandingBusTickAction, ...] = ()
    writes_performed: int = Field(default=0, ge=0)
    draft_steps_taken: tuple[str, ...] = Field(
        default=(),
        exclude_if=lambda value: not value,
        description="The draft steps the heal and lab prover nodes took on this tick (OMN-27838).",
    )
    draft_steps_failure: str = Field(
        default="",
        max_length=400,
        exclude_if=lambda value: not value,
        description="Why the hand-over of this tick's draft steps raised; the tick itself is still recorded.",
    )
    completed_at: datetime


class ModelLandingBusTickFailedEvent(BaseModel):
    """One tick a host took the lease for and could not finish, with the typed reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    scope: str
    host: str
    holder_run: str
    epoch: int = Field(..., ge=1)
    reason: EnumBusTickFailureReason
    detail: str = Field(default="", max_length=400)
    failed_at: datetime


class ModelLandingBusTickResult(BaseModel):
    """What one host did with one request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    scope: str
    host: str
    status: EnumBusTickStatus
    epoch: int | None = None
    sequence: int | None = None
    held_by_run: str | None = None
    lease_reason: str | None = None
    failure_reason: EnumBusTickFailureReason | None = None
    failure_detail: str = ""
    state_source: EnumBusTickStateSource | None = None
    actions: tuple[ModelLandingBusTickAction, ...] = ()
    draft_steps_taken: tuple[str, ...] = ()
    draft_steps_failure: str = ""


__all__: list[str] = [
    "SCOPE_PATTERN",
    "EnumBusTickFailureReason",
    "EnumBusTickStateSource",
    "EnumBusTickStatus",
    "ModelLandingBusTickAction",
    "ModelLandingBusTickCompletedEvent",
    "ModelLandingBusTickFailedEvent",
    "ModelLandingBusTickRequest",
    "ModelLandingBusTickResult",
    "ModelLandingTickLeaseRecord",
    "ModelLandingTickStateRecord",
]
