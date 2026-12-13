# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models for the shared lab lane refresh and its staleness alarm (OMN-17541)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

_DIGEST_MARK = "@sha256:"


class EnumLabLaneRefreshOutcome(StrEnum):
    APPLIED = "applied"
    ALREADY_CURRENT = "already_current"
    FAILED = "failed"


class ModelDevCandidateAnnouncement(BaseModel):
    """One announced dev runtime build: the four images the apply script needs.

    Every reference is digest-pinned. A mutable tag is not a deployable identity, so
    a hand-written tag cannot enter the apply.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_sha: str = Field(..., min_length=7)
    runtime_image_ref: str
    api_image_ref: str
    infra_migrate_image_ref: str
    cloud_migrate_image_ref: str
    announced_at: datetime

    @field_validator(
        "runtime_image_ref",
        "api_image_ref",
        "infra_migrate_image_ref",
        "cloud_migrate_image_ref",
    )
    @classmethod
    def _digest_pinned(cls, value: str) -> str:
        if _DIGEST_MARK not in value:
            raise ValueError("image reference must be digest-pinned (name@sha256:...)")
        return value


class ModelLabLaneDeployment(BaseModel):
    """One live Deployment of the lane: its running image and when that image was built."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    image: str
    image_built_at: datetime


class ModelLabLaneRefreshRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    announcement: ModelDevCandidateAnnouncement


class ModelLabLaneRefreshResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumLabLaneRefreshOutcome
    exit_code: int | None = None
    argv: list[str] = Field(default_factory=list)
    source_sha: str


class ModelLabLaneStalenessRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    newest_announced_build_at: datetime
    deployments: list[ModelLabLaneDeployment]
    read_at: datetime
    max_age_seconds: int = 86400


class ModelLabLaneStalenessResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    stale: bool
    unreadable: bool = False
    stale_deployments: list[str] = Field(default_factory=list)
    read_at: datetime
