# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed request and result of the finished-draft read (OMN-24520)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class ModelFinishedDraft(BaseModel):
    """The close-out of a worker that ended its change ready for a second reader, as its TERMINAL row says it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The worker that finished the change.
    lane: str
    ended_at: datetime
    ticket: str
    #: ``<repo>#<number>``, with no organisation.
    pr: str
    head: str


class ModelReaderLinesRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    drafts: tuple[ModelFinishedDraft, ...]
    read_at: datetime
    #: The host cell of each line.
    line_host: str


class ModelReaderLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Stands for the change and its head: one line is ever loaded for it.
    key: str
    ticket: str
    pr: str
    lane: str
    raw: str


class ModelReaderLinesResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[ModelReaderLine, ...] = ()


__all__ = [
    "ModelFinishedDraft",
    "ModelReaderLine",
    "ModelReaderLinesRequest",
    "ModelReaderLinesResult",
]
