# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed request and result of the second-reader line read (OMN-27838)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelSecondReaderLimits(BaseModel):
    """The ``second_reader_limits`` record of the settings store, which holds the only values."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lookback_seconds: int = Field(
        ge=1, description="Seconds of ledger rows read for a request."
    )
    max_lines_per_pass: int = Field(
        ge=0, description="Reading lines one plan pass may load."
    )


class ModelSecondReaderRow(BaseModel):
    """One ledger row whose text may ask for a second reader."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    row_lane: str
    raw_row: str


class ModelSecondReaderDraft(BaseModel):
    """What the PR watcher holds of one change."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    state: str = ""
    draft: bool = False
    head_sha: str = ""
    title: str = ""


class ModelSecondReaderRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelSecondReaderRow, ...]
    #: The watcher's facts by ``repo#number``.
    drafts: dict[str, ModelSecondReaderDraft]
    read_at: datetime
    max_lines: int = Field(ge=0)
    #: The words a request carries.
    phrase: str = Field(min_length=1)
    #: The host cell of each line.
    line_host: str


class ModelSecondReaderLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The change and its head: one line is ever loaded for it.
    key: str
    lane: str
    raw: str


class ModelSecondReaderResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[ModelSecondReaderLine, ...] = ()
    #: Why a change that asked loaded no line, where the read itself failed.
    unread: tuple[str, ...] = ()


__all__ = [
    "ModelSecondReaderDraft",
    "ModelSecondReaderLimits",
    "ModelSecondReaderLine",
    "ModelSecondReaderRequest",
    "ModelSecondReaderResult",
    "ModelSecondReaderRow",
]
