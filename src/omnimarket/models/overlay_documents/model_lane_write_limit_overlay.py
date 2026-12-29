# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored write limit of the workers of each lab host (OMN-28167)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLaneWriteLimitHost(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The most one worker's own folders may hold on disk, in bytes.
    max_bytes: int = Field(gt=0)


class ModelLaneWriteLimitOverlay(BaseModel):
    """A host with no row has no limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: dict[str, ModelLaneWriteLimitHost] = Field(default_factory=dict)


__all__ = ["ModelLaneWriteLimitHost", "ModelLaneWriteLimitOverlay"]
