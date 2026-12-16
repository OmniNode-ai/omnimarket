# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the queue-status lines compute node."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelQueueStatusLinesRequest(BaseModel):
    """The text of each readings file (None when the file is missing), the clock, and how old a reading may be."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    drain_map: str | None = None
    delegation_share: str | None = None
    liveness: str | None = None
    now: datetime
    max_age_seconds: int = Field(default=900, ge=1)


class ModelReadingLine(BaseModel):
    """One reading as the status tick shows it: its typed status, its age and the printed line."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: Literal["drain_map", "delegation_share", "liveness"]
    status: Literal["OK", "UNKNOWN"]
    reason: str = ""
    age_seconds: int | None = None
    line: str


class ModelQueueStatusLinesResult(BaseModel):
    """The three lines in print order and the readings they came from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[str, ...]
    readings: tuple[ModelReadingLine, ...]


__all__: list[str] = [
    "ModelQueueStatusLinesRequest",
    "ModelQueueStatusLinesResult",
    "ModelReadingLine",
]
