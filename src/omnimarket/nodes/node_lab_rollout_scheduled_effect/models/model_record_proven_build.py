# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request to record a running build as proven, and its answer (OMN-28156)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelRecordProvenBuildRequest(BaseModel):
    """The build tag the namespace runs after an update applied outside the scheduled roll."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tag: str = Field(min_length=1)


class ModelRecordProvenBuildResult(BaseModel):
    """Whether the tag was recorded, and why not when it was not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(min_length=1)
    tag: str = Field(min_length=1)
    recorded: bool
    detail: str = Field(min_length=1)


__all__: list[str] = ["ModelRecordProvenBuildRequest", "ModelRecordProvenBuildResult"]
