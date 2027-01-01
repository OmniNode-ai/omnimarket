# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the guarded Done of node_create_ticket."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class EnumGuardedAnswer(StrEnum):
    """One closed set of the protocol."""

    NOT_WRITTEN = "not_written"
    READS_DONE = "reads_done"
    UNRESOLVED = "unresolved"


class EnumFieldReading(StrEnum):
    """One closed set of the protocol."""

    KNOWN = "known"
    NULL = "null"
    UNREAD = "unread"


class EnumExpectedMatch(StrEnum):
    """One closed set of the protocol."""

    MATCH = "match"
    CHANGED = "changed"
    UNREAD = "unread"


class ModelExpectedTicket(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    issue_id: str
    state_id: str
    assignee_id: str | None
    updated_at: str
    """The tracker's time of the ticket's last change, the exact text it answered."""


class ModelFieldSeen(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reading: EnumFieldReading
    value: str = ""


class ModelJudgedTicketSeen(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    issue_id: ModelFieldSeen
    state_id: ModelFieldSeen
    assignee_id: ModelFieldSeen
    updated_at: ModelFieldSeen
