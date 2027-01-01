# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the open-work roll (OMN-25981): tracker table text in, a rolled table and a reading out."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EnumPrState(StrEnum):
    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"
    UNREAD = "unread"


class ModelLaneSighting(_Frozen):
    """One lane receipt: the lane, when it was written and whether it reads running."""

    lane: str = Field(min_length=1)
    at: str
    running: bool = True


class ModelOpenWorkRollRequest(_Frozen):
    #: The tracker's markdown text; the node reads no file.
    table_text: str
    ledger_rows: tuple[str, ...] = ()
    #: When set, the ledger could not be read and no lane owner is rolled.
    ledger_unread_reason: str = ""
    lane_sightings: tuple[ModelLaneSighting, ...] = ()
    #: Pull request ref (``repo#n``) to its state; a ref that is absent reads as unread.
    pr_states: dict[str, EnumPrState] = Field(default_factory=dict)
    #: Queue line to the queue store's ``"<state>: <reason>"``; a refused, released or held line is never rolled.
    queue_reasons: dict[str, str] = Field(default_factory=dict)
    #: Names of the inputs read, printed with a lane that was found in none of them.
    sources: tuple[str, ...] = ()
    now: str
    roll_minutes: int = Field(default=60, ge=1)
    liveness_minutes: int = Field(default=90, ge=1)
    open_section: str = "open"
    landing_owner: str = "landing-controller"


class ModelUnownedRow(_Frozen):
    """A due row that has no healthy owner, as one unowned item for the existing item record."""

    row_ref: str
    owner: str
    reason: str


class ModelUnreadRow(_Frozen):
    row_ref: str
    reason: str


class ModelOpenRow(_Frozen):
    """One row of the open section as read, whatever its due time or owner."""

    row_ref: str
    owner_cell: str
    #: The next step text, without the checked stamp: the step column, or the last cell when the table has none.
    next_step: str
    #: The next-check cell carries a closed marker (DONE or CLOSED).
    closed: bool
    #: The owner is an operator park whose date has not passed.
    parked: bool


class ModelOpenWorkRollResult(_Frozen):
    table_text: str
    open_rows: tuple[ModelOpenRow, ...] = ()
    rolled: tuple[str, ...]
    unowned: tuple[ModelUnownedRow, ...]
    unread: tuple[ModelUnreadRow, ...]
    no_date: tuple[str, ...]
    lines: tuple[str, ...]
    count_line: str


__all__ = [
    "EnumPrState",
    "ModelLaneSighting",
    "ModelOpenRow",
    "ModelOpenWorkRollRequest",
    "ModelOpenWorkRollResult",
    "ModelUnownedRow",
    "ModelUnreadRow",
]
