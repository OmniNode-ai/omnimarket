# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the scheduled roll reads and asks: member holds, the day's start, the record writer's move (OMN-27589)."""

from __future__ import annotations

from datetime import date

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

#: Tells the apply command to leave one member's overlay directory out (a recorded member hold).
LEAVE_OUT_FLAG = "--leave-out"


class ModelLabMemberHold(BaseModel):
    """One member the roll leaves on its image until ``expires_at``. ``owner`` goes into a STATUS row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    member: str = Field(pattern=r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
    owner: str = Field(pattern=r"^[A-Za-z0-9._:-]+$")
    expires_at: AwareDatetime


class ModelLabMemberHolds(BaseModel):
    """The record file of the member holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    holds: tuple[ModelLabMemberHold, ...] = ()


class ModelLabRollDay(BaseModel):
    """The window day the last roll started on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    day: date
    started_at: AwareDatetime


class ModelLabRollGateRequest(BaseModel):
    """One roll that is due: the namespace and the member holds in force."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(min_length=1)
    now: AwareDatetime
    holds: tuple[ModelLabMemberHold, ...] = ()


class ModelLabRollGateResult(BaseModel):
    """``day`` is set only when the roll may start. Otherwise ``reason`` says why not, and ``failed`` is true when a
    person has to change something: a waiting run is not a failed one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    day: date | None = None
    reason: str = ""
    failed: bool = False


class ModelRecordWriterMoveRequest(BaseModel):
    """Move the work record writer to the build with ``tag``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(min_length=1)
    tag: str = Field(min_length=1)


class ModelRecordWriterMoveResult(BaseModel):
    """What the move did, in words for the STATUS row; empty when there was nothing to move."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    note: str = ""


__all__: list[str] = [
    "LEAVE_OUT_FLAG",
    "ModelLabMemberHold",
    "ModelLabMemberHolds",
    "ModelLabRollDay",
    "ModelLabRollGateRequest",
    "ModelLabRollGateResult",
    "ModelRecordWriterMoveRequest",
    "ModelRecordWriterMoveResult",
]
