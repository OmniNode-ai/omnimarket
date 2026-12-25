# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and verdict of the delegation nightly's deploy wait (OMN-26043)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelDeployWaitRequest(BaseModel):
    """The lane the wave grades, and how long it may wait for a build on it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(min_length=1)
    bound_seconds: float = Field(gt=0)
    poll_seconds: float = Field(gt=0)


class ModelDeployWaitVerdict(BaseModel):
    """Whether the wave may start, and the words that say why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    quiet: bool
    detail: str
    reads: int = Field(ge=0)
