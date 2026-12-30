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


__all__ = ["ModelContainerLimits"]
