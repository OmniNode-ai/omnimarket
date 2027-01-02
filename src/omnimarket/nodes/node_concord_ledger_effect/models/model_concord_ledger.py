# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one pass is asked, what it reads from Concord, what it publishes and what it answers."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class EnumConcordLedgerMode(StrEnum):
    RECORD = "record"
    CHECK = "check"
    RECORD_WHEN_DUE = "record_when_due"


class ModelConcordLedgerSettings(BaseModel):
    """The contract's ``concord_ledger`` block; no field has a default in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    concord_command: tuple[str, ...] = Field(min_length=1)
    concord_agent_id: str = Field(min_length=1)
    concord_agent_kind: str = Field(min_length=1)
    command_timeout_seconds: float = Field(gt=0)
    list_limit: int = Field(ge=1)
    max_messages_per_pass: int | None = Field(ge=1)
    state_root: str
    check_min_age_seconds: int = Field(ge=0)
    ledger_lane: str = Field(min_length=1)
    ledger_window_days: int = Field(ge=1, le=31)
    ledger_clock_skew_seconds: int = Field(ge=0)
    query_page_size: int = Field(ge=1)
    query_max_pages: int = Field(ge=1)
    bus_lane: str = Field(min_length=1)
    bus_timeout_seconds: float = Field(gt=0)
    workspace_root: str


class ModelConcordListedMessage(BaseModel):
    """One record of ``concord messages --json``; fields the pass does not record are ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    message_id: str = Field(alias="messageId", min_length=1)
    sender: str = Field(alias="senderAgentId", min_length=1)
    recipient: str = Field(alias="recipientAgentId", min_length=1)
    reply_to: str | None = Field(default=None, alias="replyToMessageId")
    task_id: str | None = Field(default=None, alias="taskId")
    sent_at: AwareDatetime = Field(alias="createdAt")
    content: str


class ModelConcordMessageRecorded(BaseModel):
    """The bus event of one message; ``text`` already has anything like a login or key withheld."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: UUID
    message_id: str
    sender: str
    recipient: str
    thread: str
    reply_to: str | None
    task_id: str | None
    sent_at: datetime
    text: str
    withheld_parts: int = Field(ge=0)


class ModelConcordPendingRecord(BaseModel):
    """One redacted event with the identity needed to replay its exact append."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event: ModelConcordMessageRecorded
    request_id: UUID
    requested_at: AwareDatetime
    requesting_host: str


class ModelConcordLedgerRequest(BaseModel):
    """One pass over the Concord list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: EnumConcordLedgerMode
    now: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    settings: dict[str, object] = Field(default_factory=dict)
    """Keys laid over the contract's ``concord_ledger`` block."""


class ModelConcordLedgerResult(BaseModel):
    """What one pass found and did; message ids only, never a text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: EnumConcordLedgerMode
    status: Literal["ok", "failed"]
    """``failed`` for an unread store, a refused row or, for the check, a missing id."""
    listed: int = 0
    recorded: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    refused: tuple[str, ...] = ()
    error: str = ""
    not_due: bool = False
    """True when a pass of the same working folder started a short time ago, so nothing was read."""


__all__ = [
    "EnumConcordLedgerMode",
    "ModelConcordLedgerRequest",
    "ModelConcordLedgerResult",
    "ModelConcordLedgerSettings",
    "ModelConcordListedMessage",
    "ModelConcordMessageRecorded",
    "ModelConcordPendingRecord",
]
