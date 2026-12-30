# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the projection lag alarm reads (lag readings of one group and topic) and what it answers."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("a naive datetime is refused; give the time with its zone")
    return value


class ModelProjectionLagReading(BaseModel):
    """The lag of one consumer group on one topic, read from the broker at one time."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    observed_at: datetime
    lag_events: int = Field(ge=0)
    #: The group's committed offset at that time; the no-progress rule needs it.
    committed_offset: int | None = Field(default=None, ge=0)

    _observed_at_aware = field_validator("observed_at")(_aware)


class ModelProjectionLagAlarmRequest(BaseModel):
    """The readings of one group and topic, the time of the check and the declared bound."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    consumer_group: str = Field(min_length=1)
    topic: str = Field(min_length=1)
    readings: tuple[ModelProjectionLagReading, ...]
    checked_at: datetime
    lag_bound_events: int = Field(ge=0)
    sustained_minutes: int = Field(default=30, ge=1)
    # A newest reading older than this is an unread group, not a quiet one.
    max_reading_age_minutes: int = Field(default=10, ge=1)
    #: Set, the rule judges one partition's committed offset instead of the lag bound: it
    #: fires when records wait and the offset has not passed its highest value for this long.
    stall_after_seconds: int | None = Field(default=None, ge=1)

    _checked_at_aware = field_validator("checked_at")(_aware)

    @model_validator(mode="after")
    def _offsets_for_no_progress(self) -> ModelProjectionLagAlarmRequest:
        if self.stall_after_seconds is not None and any(
            r.committed_offset is None for r in self.readings
        ):
            raise ValueError("the no-progress rule needs every committed offset")
        return self


class ModelProjectionLagAlarmResult(BaseModel):
    """One answer: whether the alarm fires, the cause line and the figures behind it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fire: bool
    cause: str
    consumer_group: str
    topic: str
    readings_in_window: int = Field(ge=0)
    latest_lag_events: int | None = None
    above_bound_since: datetime | None = None
    dedupe_key: str
