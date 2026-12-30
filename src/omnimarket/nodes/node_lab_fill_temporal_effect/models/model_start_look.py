# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one look at a finished job text before its start: its input, its row and its settings (OMN-28621).

The input holds only what the queue pass holds. A piece it does not hold is ``None``: nothing is fetched to
fill it, the row names it as unread, and a question that needs it is not judged.
"""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

#: The version of the rules a row was judged with.
RULE_VERSION = "start-look-1"
PHASE = "before_start"


class EnumStartLookAnswer(StrEnum):
    """What one row says. ``clean`` is only ever said of a judged start: a start with no row is unknown."""

    NAMED = "named"
    NOT_JUDGED = "not_judged"
    PENDING = "pending"
    CLEAN = "clean"


class ModelStartLookAcceptance(BaseModel):
    """One criterion's acceptance by a worker, and whether it still holds at the continued head."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(min_length=1)
    accepted_by: str = Field(min_length=1)
    accepted_head: str = Field(min_length=1)
    #: Whether what the criterion covers changed since that head; None when nobody read it.
    covered_changed_since: bool | None = None


class ModelStartLookInput(BaseModel):
    """One start as the pass holds it, frozen."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    invocation_id: UUID
    lane: str = Field(min_length=1)
    ticket: str = Field(min_length=1)
    run_id: str | None = None
    attempt: int | None = Field(default=None, ge=1)
    job_text: bytes | None = None
    original_submission: str | None = None
    original_order: tuple[str, ...] | None = None
    continued: bool = False
    continued_head: str | None = None
    #: The labels the continued work's contract delivers at that head.
    contract_labels: tuple[str, ...] | None = None
    claimed_labels: tuple[str, ...] | None = None
    pending_additions: tuple[str, ...] | None = None
    #: The allowed smaller part: a repair the text declares, and the acceptances of what it leaves out.
    repair_declared: bool = False
    acceptances: tuple[ModelStartLookAcceptance, ...] | None = None
    ticket_text: str | None = None
    ticket_revision: str | None = None


class ModelStartLookFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    question: str
    verdict: str
    labels: tuple[str, ...] = ()
    reason: str = ""


class ModelStartLookRow(BaseModel):
    """What the look saw at one start."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    invocation_id: UUID
    lane: str
    ticket: str
    run_id: str | None
    attempt: int | None
    text_sha256: str | None
    rule_version: str
    code_commit: str | None
    phase: str
    looked_at: AwareDatetime
    inputs_read: tuple[str, ...]
    inputs_unread: tuple[str, ...]
    findings: tuple[ModelStartLookFinding, ...]
    answer: EnumStartLookAnswer


class ModelStartLookSettings(BaseModel):
    """The settings record that switches the look on. It holds the only values; with no record the look is off."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool
    max_text_bytes: int = Field(ge=1)
    max_look_milliseconds: int = Field(ge=1)
    max_rows_file_bytes: int = Field(ge=1)


class ModelStartLookStart(BaseModel):
    """One start the pass made."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    lane: str


class ModelStartLookCountRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    starts: tuple[ModelStartLookStart, ...]
    row_lines: tuple[str, ...] = ()


class ModelStartLookCount(BaseModel):
    """Starts by the answer of their row; a start with no readable row is unknown."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    starts: int
    named: int
    not_judged: int
    pending: int
    clean: int
    unknown: tuple[ModelStartLookStart, ...]


__all__ = [
    "PHASE",
    "RULE_VERSION",
    "EnumStartLookAnswer",
    "ModelStartLookAcceptance",
    "ModelStartLookCount",
    "ModelStartLookCountRequest",
    "ModelStartLookFinding",
    "ModelStartLookInput",
    "ModelStartLookRow",
    "ModelStartLookSettings",
    "ModelStartLookStart",
]
