# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings, request and result of the rule that sends no third job after empty endings (OMN-28209)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelEmptyEndingsSettings(BaseModel):
    """The ``lane_queue_empty_endings`` record. The store holds the only values; the rule is off until it holds both.

    Each key is set on its own, so a record may hold one of them for a while.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Empty endings in a row that stop a line, a count of jobs; 2 or more, because one loses real work.
    endings_in_a_row: int | None = Field(default=None, ge=2)
    #: How far back an ending is looked for, in seconds.
    lookback_seconds: int | None = Field(default=None, ge=1)


class ModelJobEnding(BaseModel):
    """How one earlier job of the ticket ended."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    ended_at: datetime
    outcome: str = ""
    rsd_check: str = ""
    #: The labels the job's CLAIM says it delivered.
    labels: tuple[str, ...] = ()
    #: The quoted criterion block of the job's brief; None when the brief cannot be read.
    criteria: str | None = None


class ModelEmptyEndingsRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str
    #: The waiting line's labels; empty when it names none.
    labels: tuple[str, ...] = ()
    #: The waiting line's quoted criterion block.
    criteria: str = ""
    #: The ticket's endings, newest first.
    endings: tuple[ModelJobEnding, ...] = ()
    in_a_row: int = Field(ge=2)


class ModelEmptyEndingsResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Why the line is not sent; empty means send it.
    refusal: str = ""


__all__ = [
    "ModelEmptyEndingsRequest",
    "ModelEmptyEndingsResult",
    "ModelEmptyEndingsSettings",
    "ModelJobEnding",
]
