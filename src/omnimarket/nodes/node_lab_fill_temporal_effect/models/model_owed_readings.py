# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed request and result of the owed-readings read (OMN-28330)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelOwedReadingsSettings(BaseModel):
    """The ``lane_queue_owed_readings`` record. The store holds the only values; no line is loaded until it holds both."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The most new lines one pass loads.
    max_lines_per_pass: int | None = Field(default=None, ge=1)
    #: A list whose run finished longer ago than this loads nothing.
    max_list_age_seconds: int | None = Field(default=None, ge=1)


class ModelOwedReadingsRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The records the topic holds.
    publications: tuple[bytes, ...]
    read_at: datetime
    max_lines: int = Field(ge=1)
    max_list_age_seconds: int = Field(ge=1)
    #: The host cell of each line.
    line_host: str
    #: The command a worker records its reading with.
    record_command: str


class ModelOwedReadingLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Stands for the ticket, the requirement text and the merged changes: one line is ever loaded for it.
    key: str
    ticket: str
    label: str
    lane: str
    raw: str


class ModelOwedReadingsResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[ModelOwedReadingLine, ...] = ()
    #: Why the list, or an entry of it, loaded no line.
    unread: tuple[str, ...] = ()


__all__ = [
    "ModelOwedReadingLine",
    "ModelOwedReadingsRequest",
    "ModelOwedReadingsResult",
    "ModelOwedReadingsSettings",
]
