# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_lab_unit_wait."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, JsonValue


class EnumLabUnitWaitStep(StrEnum):
    """One closed set of the protocol."""

    SEND = "send"
    SHOWN = "shown"
    END = "end"
    READ_CEILING = "read_ceiling"
    NOT_WAITING = "not_waiting"
    KEEP_WAITING = "keep_waiting"
    ASK_AGAIN = "ask_again"
    GIVE_UP = "give_up"


class EnumLabUnitWaitSay(StrEnum):
    """One closed set of the protocol."""

    ASKING_AGAIN = "asking_again"
    CAPPED = "capped"
    CEILING_ABSENT = "ceiling_absent"
    CEILING_UNREAD = "ceiling_unread"
    NOT_ASKED = "not_asked"
    CEILING_NOT_USABLE = "ceiling_not_usable"
    WAITED = "waited"
    PLACEMENT = "placement"


class EnumLabUnitWaitExit(StrEnum):
    """One closed set of the protocol."""

    SHOWN = "shown"
    GAVE_UP = "gave_up"
    NOTHING_JUDGED = "nothing_judged"
    REFUSED = "refused"


class EnumLabUnitCeilingSource(StrEnum):
    """One closed set of the protocol."""

    VALUE = "value"
    ABSENT = "absent"
    UNREAD = "unread"


class EnumLabUnitWaitMark(StrEnum):
    """One closed set of the protocol."""

    ABSENT = "absent"
    UNREAD = "unread"
    UNUSABLE = "unusable"
    NOT_ASKED = "not asked"


class ModelLabUnitEffectiveWait(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seconds: int | None
    mark: EnumLabUnitWaitMark | None


class ModelLabUnitHostReason(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host_name: str
    reason: str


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


class ModelLabUnitWaitAnswer(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step: EnumLabUnitWaitStep
    ends: bool
    deadline: float | None
    wait_seconds: float
    seen: tuple[ModelLabUnitReading, ...]
    told_reason: str
    waited_seconds: float
    said: tuple[EnumLabUnitWaitSay, ...]


class ModelNodeLabUnitWaitRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    wait_asked: int | None
    ceiling: JsonValue
    ceiling_source: EnumLabUnitCeilingSource
    seen: tuple[ModelLabUnitReading, ...]
    heard: tuple[ModelLabUnitReading, ...]
    dry_run: bool
    placed: bool
    refusal: str
    ceiling_read: bool
    previous_deadline: float | None
    now: float
    host_reasons: tuple[ModelLabUnitHostReason, ...]
    need_tools: tuple[str, ...]
    held_reason: str
    hosts_unjudged: bool


class ModelNodeLabUnitWaitResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: ModelLabUnitWaitAnswer
    exit_word: EnumLabUnitWaitExit
