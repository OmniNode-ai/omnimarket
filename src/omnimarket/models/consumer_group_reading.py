# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read-only consumer-group reading: counts and names only (OMN-18505).

No field carries a record value, a login or a broker address.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

READ_ONLY_REFUSAL = (
    "the consumer-group reading is read-only: it reads group state, members, lag, "
    "end offsets and run counts, and holds no operation that resets an offset, "
    "deletes a group or writes a record"
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelConsumerGroupReadingRequest(_Frozen):
    bus_lane: str = Field(min_length=1)
    groups: tuple[str, ...] = Field(min_length=1)
    delegation_hours: int = Field(default=0, ge=0, le=24)
    action: str = "read"
    #: The time the run counts end at; now when absent.
    as_of: datetime | None = None

    @field_validator("action")
    @classmethod
    def _read_only(cls, value: str) -> str:
        if value != "read":
            raise ValueError(f"action {value!r} is refused: {READ_ONLY_REFUSAL}")
        return value


class ModelTopicPartitionKey(_Frozen):
    topic: str
    partition: int = Field(ge=0)


class ModelGroupMember(_Frozen):
    """One member by its broker member id, with the partitions it holds as ``topic:n``."""

    member: str
    partitions: tuple[str, ...]


class ModelPartitionLag(_Frozen):
    topic: str
    partition: int = Field(ge=0)
    committed_offset: int | None
    end_offset: int = Field(ge=0)
    lag: int | None = Field(ge=0)


class ModelGroupReading(_Frozen):
    """``exists`` is False, and ``state`` NOT_FOUND, for a name the broker does not list."""

    name: str
    exists: bool
    state: str
    member_count: int = Field(ge=0)
    members: tuple[ModelGroupMember, ...]
    partitions: tuple[ModelPartitionLag, ...]
    total_lag: int | None


class ModelTopicEndOffsets(_Frozen):
    topic: str
    partition_count: int = Field(ge=0)
    end_offset_total: int = Field(ge=0)
    retained_messages: int = Field(ge=0)


class ModelHourRuns(_Frozen):
    """One hour of delegation runs. ``without_terminal`` is None when the requests cannot be read."""

    hour: datetime
    started: int = Field(ge=0)
    finished: int = Field(ge=0)
    without_terminal: int | None = Field(ge=0)


class ModelConsumerGroupReading(_Frozen):
    bus_lane: str
    observed_at: datetime
    scope: Literal["read-only"] = "read-only"
    status: Literal["OK", "FAIL"]
    groups: tuple[ModelGroupReading, ...] = ()
    topics: tuple[ModelTopicEndOffsets, ...] = ()
    delegation_runs: tuple[ModelHourRuns, ...] = ()
    delegation_note: str = ""
    unidentified_records: int = Field(default=0, ge=0)
    error: str = ""
