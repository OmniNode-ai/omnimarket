# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the approved-folder write guard and the stray file detector (OMN-27167)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelWritePathGuardRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(min_length=1)
    cwd: str | None = None
    tool: str | None = None


class ModelWritePathGuardResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed: bool
    reason: str
    resolved_path: str


class ModelStrayFileDetectRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelStrayFileDetectResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    stray_paths: tuple[str, ...] = ()
    stray_count: int = 0
    settings_error: str | None = None


__all__ = [
    "ModelStrayFileDetectRequest",
    "ModelStrayFileDetectResult",
    "ModelWritePathGuardRequest",
    "ModelWritePathGuardResult",
]
