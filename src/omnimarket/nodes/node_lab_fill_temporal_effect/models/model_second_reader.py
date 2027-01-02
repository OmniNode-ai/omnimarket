# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed request and result of the second-reader line read (OMN-27838)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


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


class ModelSecondReaderReadyEndings(BaseModel):
    """Which writer endings ask for a reader without words; the names are the contract's ``ready_endings`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The result cells of a TERMINAL row.
    cells: tuple[str, ...] = Field(min_length=1)
    #: False where the history could not be read whole: an ending then withdraws and never asks.
    cells_ask: bool = True
    ready: str = Field(min_length=1)
    not_ready: str = Field(min_length=1)
    #: The work kinds of a CLAIM whose ending asks.
    claim_work_kinds: tuple[str, ...]
    #: The cell a CLAIM with no work kind must carry for its ending to ask.
    claim_cell_without_work_kind: str = Field(min_length=1)
    #: A lane whose name matches one of these, or whose CLAIM carries one of the reader work kinds, is a reader. Its
    #: ending never asks, and its verdict answers the head it names.
    reader_lane_patterns: tuple[str, ...]
    #: Name shapes that mark a reader only when the lane's CLAIM names a pull request in a pr= cell.
    claim_named_reader_lane_patterns: tuple[str, ...]
    reader_work_kinds: tuple[str, ...]
    #: A reader's ending with no ready and no not-ready value is a verdict only with one of these outcomes.
    verdict_outcomes: tuple[str, ...]
    #: The cell only a reader's ending carries. With it the lane is a reader of any name, and the cell alone says what was
    #: answered: one of the verdict words answers the head it names, any other word answers nothing.
    verdict_cell: str = Field(min_length=1)
    verdict_words: tuple[str, ...] = Field(min_length=1)
    #: The result value of a reader that reached no verdict.
    cannot_check: str = Field(min_length=1)
    #: The words of the TERMINAL read: every ending that can ask, withdraw or answer a head carries them.
    endings_term: str = Field(min_length=1)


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
    #: These requests precede the ordinary rows in read, sharing the same limit and load.
    priority_rows: tuple[ModelSecondReaderRow, ...] = ()
    dry_run: bool = False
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


class ModelSecondReaderOutcome(BaseModel):
    """What one plan pass did with the changes that asked, kept in the plan step's answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    eligible: int = 0
    would_load: int = 0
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


class ModelSecondReaderAskedRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelSecondReaderRow, ...]
    phrase: str = Field(min_length=1)
    ready_endings: ModelSecondReaderReadyEndings
    #: The start of the rows read; a CLAIM before it is not observed.
    covers_from: AwareDatetime


class ModelSecondReaderAskedResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The standing request of each change as the row that asks, by ``repo#number``. A READY ending carries the words.
    asking: dict[str, ModelSecondReaderRow] = Field(default_factory=dict)
    #: READY endings bound to no CLAIM, by ``repo#number``.
    unbound: dict[str, str] = Field(default_factory=dict)


class ModelSecondReaderPassRequest(BaseModel):
    """One pass: the runtime's own reads and load are handed over, so the pass holds no second copy of either."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    config: Any
    queue: Any
    env: Any
    now: Callable[[], datetime]
    #: The lane rows of the claim window, as the plan read them.
    lanes: Any
    lanes_window: tuple[datetime, datetime]
    limits_store: Any = None
    #: Count every eligible head; load and settle nothing.
    dry_run: bool = False
    #: The free places of the running lanes, which bound the lines of one pass beside the stored limit.
    free_places: int | None = Field(default=None, ge=0)
    #: A change whose title carries one of these gets its line first; the rest follow. Oldest request first in each.
    first_terms: tuple[str, ...] = ()
    read_rows: Callable[..., list[dict[str, Any]]]
    read_limits: Callable[..., ModelSecondReaderLimits]
    load: Callable[..., tuple[dict[str, Any], Sequence[Any]]]
    row_time: Callable[[dict[str, Any]], datetime]
    #: What ``read_rows`` raises when a read fails.
    read_error: type[Exception]
    #: The queue states of a line that holds nothing any more.
    ended_states: tuple[str, ...]
    #: The environment name that points at another PR watcher state.
    watcher_env: str
    #: The queue document a settled head is kept under.
    settled_prefix: str
    decide: Callable[[ModelSecondReaderAskedRequest], ModelSecondReaderAskedResult]
    outcome: Callable[[ModelSecondReaderOutcomeRequest], ModelSecondReaderOutcome]


__all__ = [
    "ModelSecondReaderAskedRequest",
    "ModelSecondReaderAskedResult",
    "ModelSecondReaderDraft",
    "ModelSecondReaderLimits",
    "ModelSecondReaderLine",
    "ModelSecondReaderOutcome",
    "ModelSecondReaderOutcomeRequest",
    "ModelSecondReaderPassRequest",
    "ModelSecondReaderReadyEndings",
    "ModelSecondReaderRequest",
    "ModelSecondReaderResult",
    "ModelSecondReaderRow",
]
