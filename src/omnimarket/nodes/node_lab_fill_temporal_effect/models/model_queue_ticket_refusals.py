# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lines of one queue load, and what their tickets refuse."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_pr_duplicate_guard import ModelOpenPr


class ModelQueueTicketRefusalsRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The load's lines by lane name, as tab cells.
    lines: dict[str, str]
    #: A ticket id to its facts, or None when it could not be read.
    read_ticket: Callable[[str], Any]
    #: The load's environment, which names the settings store and may name the admitted assignees.
    env: dict[str, str]
    #: The queue's declared config, the ``lane_queue`` section of the node contract.
    config: dict[str, Any] = Field(default_factory=dict)
    #: ``(repository, ticket)`` to that ticket's open drafts there with the files each changes (``touch`` None when
    #: not read), or None when the open changes could not be read; the handler's own reader when not given.
    read_open_drafts: Callable[[str, str], tuple[ModelOpenPr, ...] | None] | None = None


class ModelQueueTicketRefusal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    ticket: str
    reason: str


class ModelQueueTicketRefusals(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: dict[str, str]
    refused: tuple[ModelQueueTicketRefusal, ...]
    #: Kept lines whose ticket was not read for a doubled label.
    labels_unread: tuple[str, ...]
    #: Kept code lines whose ticket's assignee, or the admission to judge it by, was not read.
    assignees_unread: tuple[str, ...]
    #: Kept lines whose fix site could not be judged against the ticket's open drafts.
    drafts_unread: tuple[str, ...] = ()


__all__ = [
    "ModelQueueTicketRefusal",
    "ModelQueueTicketRefusals",
    "ModelQueueTicketRefusalsRequest",
]
