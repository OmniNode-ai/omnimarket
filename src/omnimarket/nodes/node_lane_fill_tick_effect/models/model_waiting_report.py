# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill pass's waiting report: the lines it read and the one ledger MSG it sends (OMN-28116)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")

__all__ = [
    "ModelWaitingLine",
    "ModelWaitingReportPlan",
    "ModelWaitingReportRequest",
]


class ModelWaitingLine(BaseModel):
    """One line the pass left waiting or closed, with the reason and the seconds since it was loaded."""

    model_config = _FROZEN

    lane: str = Field(min_length=1)
    reason: str
    #: None when the queue holds no load time for the line.
    age_s: int | None = None
    p0: bool = False


class ModelWaitingReportRequest(BaseModel):
    model_config = _FROZEN

    at: datetime
    sender: str = Field(min_length=1)
    parent: str = Field(min_length=1)
    #: The lines this pass closed that no job will send again, and those an earlier pass failed to report.
    closed: tuple[ModelWaitingLine, ...] = ()
    #: The lines still waiting after the pass.
    waiting: tuple[ModelWaitingLine, ...] = ()
    #: The pass had room and lines waiting and placed none.
    nothing_placed: bool = False
    p0_after_s: int = Field(ge=0)
    #: The key of each line and reason already reported.
    sent: tuple[str, ...] = ()
    #: Seconds from the job's start to the first placement; None when the pass started none.
    first_placement_after_s: int | None = None
    spent_s: int = Field(ge=0)


class ModelWaitingReportPlan(BaseModel):
    """The one MSG row to append; ``row`` is empty when there is nothing new to say."""

    model_config = _FROZEN

    row: str = ""
    request_id: str = ""
    keys: tuple[str, ...] = ()
    lanes: tuple[str, ...] = ()
