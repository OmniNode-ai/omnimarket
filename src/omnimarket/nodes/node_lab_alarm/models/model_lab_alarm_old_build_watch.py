# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The old-build watch declared in the contract: watched workloads and their age bound."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelWatchedWorkload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    subject: str = Field(min_length=1)
    namespace: str = Field(min_length=1)
    deployment: str = Field(min_length=1)


class ModelOldBuildWatch(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_age_seconds: float = Field(gt=0)
    workloads: tuple[ModelWatchedWorkload, ...] = Field(min_length=1)


__all__ = ["ModelOldBuildWatch", "ModelWatchedWorkload"]
