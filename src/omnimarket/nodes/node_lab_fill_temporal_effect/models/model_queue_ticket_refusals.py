# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lines of one queue load, and what their tickets refuse."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class ModelQueueTicketRefusalsRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The load's lines by lane name, as tab cells.
    lines: dict[str, str]
    #: A ticket id to its facts, or None when it could not be read.
    read_ticket: Callable[[str], Any]
    #: The load's environment, which names the settings store and may name the admitted assignees.
    env: dict[str, str]
    #: The lane queue the lines go into; None judges no line against the work it holds.
    queue: Any = None
    #: The node's contract config: the ledger read, the change state and the clones.
    config: dict[str, Any] = {}
    #: The load's clock.
    now: Callable[[], datetime] | None = None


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


__all__ = [
    "ModelQueueTicketRefusal",
    "ModelQueueTicketRefusals",
    "ModelQueueTicketRefusalsRequest",
]
