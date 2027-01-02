# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the lab dev build decision (OMN-27641)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

_Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]


class EnumDevBuildAction(StrEnum):
    """What one poll of the lab dev build does."""

    BUILD = "build"
    SKIP = "skip"
    HOLD = "hold"
    WAIT = "wait"


class ModelDevBuild(BaseModel):
    """A build the lab dev build made earlier, as its own image labels record it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tag: str = Field(min_length=1)
    head: str
    extras: str
    base: str


class ModelRegistryReading(BaseModel):
    """What the registry says about the runtime repository: the infra base and our newest build."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_tag: str = Field(min_length=1)
    newest_build: ModelDevBuild | None


class ModelInfraBaseReading(BaseModel):
    """The infra dev head, its commit time, the runtime bases the registry lists, and how long to wait for one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head: str
    head_committed_at: datetime
    base_tags: tuple[str, ...]
    wait_seconds: int = Field(gt=0)


class ModelLabDevBuildDemand(BaseModel):
    """An early build requested for one specific dev revision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: Literal["lab-update", "runtime-image-change"]
    head: _Commit


class ModelLabDevBuildDecisionRequest(BaseModel):
    """The dev head, the pinned commits, the registry reading and the clock."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head: _Commit
    extras: tuple[str, ...]
    base_tag: str = Field(min_length=1)
    newest_build: ModelDevBuild | None
    api_tags: tuple[str, ...]
    now: AwareDatetime
    infra: ModelInfraBaseReading | None = None
    demand: ModelLabDevBuildDemand | None = None


class ModelLabDevBuildDecisionResult(BaseModel):
    """Build, skip, hold or wait, why, and the tag a build is pushed under."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: EnumDevBuildAction
    reason: str
    head: str
    tag: str
    base_tag: str
    extras: tuple[str, ...]


__all__: list[str] = [
    "EnumDevBuildAction",
    "ModelDevBuild",
    "ModelInfraBaseReading",
    "ModelLabDevBuildDecisionRequest",
    "ModelLabDevBuildDecisionResult",
    "ModelLabDevBuildDemand",
    "ModelRegistryReading",
]
