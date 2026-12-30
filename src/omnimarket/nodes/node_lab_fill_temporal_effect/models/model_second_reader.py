# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed request and result of the second-reader line read (OMN-27838)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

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


class ModelSecondReaderOutcomeRequest(BaseModel):
    """One pass's read, and the runtime's own readers and queue writes, handed over so none has a second copy."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    read: ModelSecondReaderRequest
    #: The delivered labels of a change's contract, as the queue door reads them.
    read_delivers: Callable[[str, str], Any]
    accepted: Callable[[str, str, str], bool | None]
    #: The lane that holds a change, or empty.
    held: Callable[[str, str], str]
    #: Whether a ``repo#number@head`` already has its line.
    settled: Callable[[str], bool]
    #: Load the lines' text into the queue; the refusals it answers carry ``lane`` and ``reason``.
    load: Callable[[str], Sequence[Any]]
    #: Record a ``repo#number@head`` as answered by a lane.
    settle: Callable[[str, str], None]
    #: Whether the load neither stored nor refused this lane's line: its refusal then says why it was left.
    left_out: Callable[[str], bool] = lambda _lane: False


class ModelSecondReaderOutcome(BaseModel):
    """What one plan pass did with the changes that asked, kept in the plan step's answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The lanes of the lines the pass stored.
    loaded: tuple[str, ...] = ()
    #: The lines the queue's load refused, each with its reason.
    refused: tuple[str, ...] = ()
    #: The changes that asked while a lane held them, each with its holder.
    held: tuple[str, ...] = ()
    #: Why any other change that asked got no line.
    passed_over: tuple[str, ...] = ()
    #: What the pass could not read, or how the pass failed.
    unread: tuple[str, ...] = ()


__all__ = [
    "ModelSecondReaderDraft",
    "ModelSecondReaderLimits",
    "ModelSecondReaderLine",
    "ModelSecondReaderOutcome",
    "ModelSecondReaderOutcomeRequest",
    "ModelSecondReaderRequest",
    "ModelSecondReaderResult",
    "ModelSecondReaderRow",
]
