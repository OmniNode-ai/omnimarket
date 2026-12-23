# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input and output of one collection tick."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelCiJobCollectRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    now: AwareDatetime
    #: Read and judge, but write nothing and send nothing.
    probe: bool = False
    #: A job cut longer ago than this is stored and not alarmed, so a first tick does not post history.
    alarm_max_age_hours: int = Field(default=24, ge=1)
    #: The bound on each docker or git read.
    read_timeout_seconds: float = Field(default=60, gt=0)


class ModelDeclaredLimit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    minutes: int | None
    source: str


class ModelCiJobCollectResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ran_at: AwareDatetime
    #: Finished jobs parsed by this tick.
    read: int
    stored: int
    unfinished: int
    #: Logs this tick could not read or parse; each is tried again.
    unreadable: tuple[str, ...]
    unknown_limit: int
    limit_hits: int
    alarms_raised: int
    alarms_failed: int


__all__ = [
    "ModelCiJobCollectRequest",
    "ModelCiJobCollectResult",
    "ModelDeclaredLimit",
]
