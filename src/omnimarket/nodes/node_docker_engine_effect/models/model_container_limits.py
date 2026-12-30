# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared limits of a container that run_container starts (OMN-28167)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelContainerLimits(BaseModel):
    """Docker reads 0 and -1 as unlimited, so neither passes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    memory: str = Field(pattern=r"^[1-9][0-9]*[bkmg]$")
    memory_swap: str = Field(pattern=r"^[1-9][0-9]*[bkmg]$")
    pids_limit: int = Field(ge=1)


class ModelSigtermRemoval(BaseModel):
    """How long, and how often, a removal looks again after a SIGTERM."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    wait_s: float = Field(gt=0, le=60)
    poll_s: float = Field(gt=0, le=1)


__all__ = ["ModelContainerLimits", "ModelSigtermRemoval"]
