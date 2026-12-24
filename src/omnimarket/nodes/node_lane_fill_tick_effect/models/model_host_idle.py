# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A placement host that takes no lane while lines wait: what a pass read, and which hosts to alarm (OMN-28116 AC15)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")

__all__ = [
    "ModelHostIdleAlarm",
    "ModelHostIdlePlan",
    "ModelHostIdleRequest",
    "ModelHostIdleSettings",
]


class ModelHostIdleSettings(BaseModel):
    """The contract's ``host_idle``."""

    model_config = _FROZEN

    #: A host that took no lane for this long, while lines waited, is alarmed.
    after_s: int = Field(ge=1)
    #: Lane name prefixes of other dispatchers, whose lanes reach a host that refuses every line of the queue.
    not_from_queue: tuple[str, ...]


class ModelHostIdleRequest(BaseModel):
    """One pass's reading and what earlier passes kept."""

    model_config = _FROZEN

    now: datetime
    after_s: int = Field(ge=1)
    #: The hosts placement may use.
    hosts: tuple[str, ...]
    #: Lines still waited and the count was under the floor when the pass ended.
    waiting: bool
    #: When the unbroken run of such passes began; None when the last pass was not one.
    waiting_since: datetime | None = None
    #: When each host last took a lane of the queue or was seen to hold one.
    taken_at: Mapping[str, datetime] = Field(default_factory=dict)
    #: The hosts alarmed and not yet seen to take a lane, with the time of the alarm.
    alarmed: Mapping[str, datetime] = Field(default_factory=dict)


class ModelHostIdleAlarm(BaseModel):
    model_config = _FROZEN

    host: str
    detail: str


class ModelHostIdlePlan(BaseModel):
    model_config = _FROZEN

    waiting_since: datetime | None = None
    alarms: tuple[ModelHostIdleAlarm, ...] = ()
    #: Alarmed hosts that took a lane since: their alarm ends.
    recovered: tuple[str, ...] = ()
