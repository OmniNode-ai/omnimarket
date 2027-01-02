# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The newest build a namespace was rolled to and passed its check on (OMN-28156)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints


class ModelProvenBuildHold(BaseModel):
    """One container, ``workload/container``, left on another build until ``until``, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workload: str = Field(
        pattern=r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?/[a-z0-9]([a-z0-9-]*[a-z0-9])?$"
    )
    reason: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
    ]
    until: AwareDatetime


class ModelProvenBuild(BaseModel):
    """The build tag, the namespace that ran it and when its check passed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(min_length=1)
    tag: str = Field(min_length=1)
    proven_at: datetime
    #: The containers the check did not cover, each until its own end (OMN-28116).
    holds: tuple[ModelProvenBuildHold, ...] = Field(
        default=(), exclude_if=lambda holds: not holds
    )


__all__: list[str] = ["ModelProvenBuild", "ModelProvenBuildHold"]
