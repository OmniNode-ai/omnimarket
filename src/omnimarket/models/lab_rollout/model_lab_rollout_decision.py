# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the lab rollout decision (OMN-27589)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumRolloutAlarmKind(StrEnum):
    """Why a running image raises an alarm."""

    STALE_IMAGE = "stale_image"
    TAG_ABSENT_FROM_REGISTRY = "tag_absent_from_registry"


class ModelWorkloadImage(BaseModel):
    """One image a workload of the namespace runs, and the tag it runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    image: str = Field(min_length=1)
    tag: str = Field(min_length=1)


class ModelLabRolloutDecisionRequest(BaseModel):
    """The registry's tags, the images the workloads run, the clock and the namespace to roll."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    registry_tags: tuple[str, ...]
    workload_images: tuple[ModelWorkloadImage, ...]
    now: datetime
    namespace: str = Field(min_length=1)
    max_age_hours: int = Field(default=24, ge=1)


class ModelRoll(BaseModel):
    """One roll of a namespace from the tag it runs to the newest tag."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str
    from_tag: str
    to_tag: str


class ModelRolloutAlarm(BaseModel):
    """One alarm about one running image."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EnumRolloutAlarmKind
    image: str
    tag: str
    detail: str


class ModelLabRolloutDecisionResult(BaseModel):
    """The newest tag by build time, at most one roll, and the alarms."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    newest_tag: str | None
    roll: ModelRoll | None
    alarms: tuple[ModelRolloutAlarm, ...]


__all__: list[str] = [
    "EnumRolloutAlarmKind",
    "ModelLabRolloutDecisionRequest",
    "ModelLabRolloutDecisionResult",
    "ModelRoll",
    "ModelRolloutAlarm",
    "ModelWorkloadImage",
]
