# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request, settings and result of the reading queue-place takes before it sends a job (OMN-28209)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumAlreadyMet(StrEnum):
    """What queue-place does with the line."""

    NOTHING_CHANGED = "NOTHING-CHANGED"
    PROCEED = "PROCEED"


class ModelAlreadyMetSettings(BaseModel):
    """The ``lane_queue_read_first`` settings document; an empty host leaves the step off."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The one pool host the reading is placed on.
    host: str = ""
    #: The whole reading, placement included; past it the job is placed.
    time_limit_seconds: int = Field(default=150, ge=1, le=600)


class ModelAlreadyMetRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    ticket: str
    repo: str
    brief: str
    pr: str


class ModelAlreadyMetResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumAlreadyMet
    reason: str = ""
    head: str = ""
    rsd_version: str = ""
    #: Each command with its exit code and output tail; empty unless NOTHING-CHANGED.
    readings: str = ""
