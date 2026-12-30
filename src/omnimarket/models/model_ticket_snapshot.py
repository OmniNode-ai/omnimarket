# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One ticket as the ticket node last read it: what a read answers and what is kept (OMN-27938)."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.models.model_guarded_done import ModelExpectedTicket
from omnimarket.models.model_ticket_io import (
    ModelTicketChild,
    ModelTicketStateTransition,
)


class ModelTicketSnapshot(BaseModel):
    """A ticket read at ``read_at``; a part that was not read is None or says why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    ticket_url: str
    title: str
    description: str
    ticket_status: str
    assignee: str
    assignee_id: str = ""
    chain_read: bool
    chain_unread_reason: str = ""
    parent_id: str = ""
    project_id: str = ""
    project_name: str = ""
    children: list[ModelTicketChild] | None = None
    attachment_urls: list[str] | None = None
    history: list[ModelTicketStateTransition] | None = None
    history_unread_reason: str = ""
    history_next: str | None = None
    """The cursor of the next history page not read yet; None when ``history`` is whole."""
    writer_id: str = ""
    judged: ModelExpectedTicket | None = None
    """Set by a judging read that read every part; such a copy is never kept."""
    read_at: AwareDatetime
    full: bool
    """False for a batch read that did not ask for relations, history and writer."""
