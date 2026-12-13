# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed models for Time Machine local snapshot thinning (host hygiene).

Every setting is a required field: the caller states what the node overlay
declared, and the decision carries no default of its own.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelLocalSnapshot(_Frozen):
    """One local snapshot as ``tmutil listlocalsnapshots`` names it."""

    name: NonEmptyStr
    date: datetime


class ModelLocalSnapshotThinningRequest(_Frozen):
    snapshots: tuple[ModelLocalSnapshot, ...]
    #: Free space on the root volume, in percent (0 to 100).
    free_percent: float = Field(ge=0, le=100)
    #: The newest N snapshots are always kept.
    keep_newest: int = Field(ge=0)
    #: Thin only while free space is under this percent.
    thin_below_free_percent: float = Field(ge=0, le=100)
    #: Names of snapshots the backup is mounting; never deleted.
    mounted_names: tuple[str, ...]


class ModelLocalSnapshotThinningDecision(_Frozen):
    delete: tuple[ModelLocalSnapshot, ...]
    kept: tuple[ModelLocalSnapshot, ...]
    #: ``free_space_ok`` when nothing is thinned for space, otherwise ``thinned``.
    reason: NonEmptyStr


__all__: list[str] = [
    "ModelLocalSnapshot",
    "ModelLocalSnapshotThinningDecision",
    "ModelLocalSnapshotThinningRequest",
]
