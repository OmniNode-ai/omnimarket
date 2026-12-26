# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What copying a mirror from one another tick keeps is asked to do and what it did (OMN-19998)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class EnumHostMirrorSeedStatus(StrEnum):
    #: The window's rows were copied; the record needs no read.
    SEEDED = "seeded"
    #: The kept mirror's newest row is older than the bound, or it holds no row in the window; nothing was written.
    STALE = "stale"
    #: There is no kept mirror to copy, or it cannot be read; nothing was written.
    ABSENT = "absent"


class ModelHostMirrorSeedRequest(BaseModel):
    """The mirror a host timer keeps, where the copy goes and how old its newest row may be."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_path: Path
    mirror_path: Path
    window_seconds: int = Field(gt=0)
    max_age_seconds: int = Field(gt=0)
    now: datetime | None = None


class ModelHostMirrorSeedResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: EnumHostMirrorSeedStatus
    rows_written: int = Field(default=0, ge=0)
    newest_row_ts: datetime | None = None
    detail: str
