# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_lab_unit_wait."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class EnumLabUnitWaitStep(StrEnum):
    """One closed set of the protocol."""

    PROCEED = "proceed"
    END = "end"
    READ_CEILING = "read_ceiling"
    NOT_WAITING = "not_waiting"
    KEEP_WAITING = "keep_waiting"
    ASK_AGAIN = "ask_again"
    GIVE_UP = "give_up"


class ModelLabUnitReading(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host_name: str
    advertised_at: datetime


class ModelLabUnitWaitVerdict(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step: EnumLabUnitWaitStep
    deadline: float | None = None
    capped: bool = False


class ModelNodeLabUnitWaitRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    wait_asked: int | None
    ceiling: int | None
    seen: tuple[ModelLabUnitReading, ...]
    heard: tuple[ModelLabUnitReading, ...]
    dry_run: bool
    placed: bool
    refusal: str
    ceiling_read: bool
    previous_deadline: float | None
    now: float


class ModelNodeLabUnitWaitResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    next_step: ModelLabUnitWaitVerdict
