# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request and result of moving the factory-namespace CronJobs under a branch pin (OMN-28116)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelFactoryJobFollowRequest(BaseModel):
    """The factory image of the proven build, ``<repository>:<tag>``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    factory_image: str = Field(min_length=1)


class ModelFactoryJobFollowResult(BaseModel):
    """What moved, and what could not: ``namespace/cronjob``, or the namespace when it could not be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    moved: tuple[str, ...] = ()
    not_moved: tuple[str, ...] = ()


__all__: list[str] = ["ModelFactoryJobFollowRequest", "ModelFactoryJobFollowResult"]
