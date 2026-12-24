# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where a clone keeps its test environment (OMN-28225)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelEnvironmentLayout(BaseModel):
    """Clone-relative paths: the test requirements, the stamp of what the environment was built from, its interpreter."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requirements: str = Field(min_length=1)
    stamp: str = Field(min_length=1)
    interpreter: str = Field(min_length=1)


__all__ = ["ModelEnvironmentLayout"]
