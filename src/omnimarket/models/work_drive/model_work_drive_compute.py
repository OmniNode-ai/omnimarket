# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rows of one change, its reading and the answer, shared by the work drive nodes."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: The verdict words of a reading. A row may write them in any letter case.
_VERDICT_WORDS: frozenset[str] = frozenset({"accepted", "refused", "incomplete"})


class EnumChangeState(StrEnum):
    """One closed set of the protocol."""

    OPEN = "OPEN"
    MERGED = "MERGED"
    CLOSED = "CLOSED"


class ModelWorkRow(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stamp: str
    row_id: str
    kind: str
    lane: str
    outcome: str | None
    head: Annotated[str, Field(min_length=7)] | None
    verdict: str | None
    lane_ended: bool = False

    @field_validator("verdict")
    @classmethod
    def _fold_verdict_word(cls, value: str | None) -> str | None:
        """Lower-case one of the verdict words; every other value stays as written."""
        if value is not None and value.lower() in _VERDICT_WORDS:
            return value.lower()
        return value


class ModelReaderNeeded(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    needed: bool
    reason: str
    head: str | None
    writer: str | None
    since: str | None
    row_id: str | None


class ModelChangeNow(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: EnumChangeState | None
    draft: bool | None
    head: Annotated[str, Field(min_length=7)] | None
    fresh: bool
    holds: tuple[str, ...] | None
    #: Whether a required check of this head is red; None when that was not read.
    required_red: bool | None = None


class ModelStepDue(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    due: bool
    reason: str


class ModelWorkDriveAnswer(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reader: ModelReaderNeeded
    step: ModelStepDue
    owner: str
    obligation_id: str | None


class ModelWorkDriveComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelWorkRow, ...]
    ended_with_draft: frozenset[str]
    now: ModelChangeNow
    repository: str
    number: int
    generation: int


class ModelWorkDriveComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: ModelWorkDriveAnswer
