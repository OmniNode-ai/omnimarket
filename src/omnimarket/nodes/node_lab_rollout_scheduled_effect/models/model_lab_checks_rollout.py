# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One apply of the tracked lab-checks manifests: what was asked and what happened (OMN-28166)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ModelLabChecksRolloutRequest(BaseModel):
    """The overlay clone and ref to apply from, the manifest directory in it and the namespace."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    overlay_clone: Path
    ref: str = Field(min_length=1)
    directory: str = Field(min_length=1)
    namespace: str = Field(min_length=1)


class ModelLabChecksNotApplied(BaseModel):
    """One object that was not applied, as kind/name, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class ModelLabChecksRolloutReceipt(BaseModel):
    """The objects applied and the objects not applied, each named."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    applied: tuple[str, ...] = ()
    not_applied: tuple[ModelLabChecksNotApplied, ...] = ()


__all__: list[str] = [
    "ModelLabChecksNotApplied",
    "ModelLabChecksRolloutReceipt",
    "ModelLabChecksRolloutRequest",
]
