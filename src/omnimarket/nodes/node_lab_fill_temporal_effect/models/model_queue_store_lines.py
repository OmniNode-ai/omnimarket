# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request and answer of storing queue lines."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelQueueStoreLines(BaseModel):
    """The lines one load stores, after its intake checks."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: dict[str, str]
    loaded_at: str = Field(min_length=1)
    held: bool = False
    hold_reason: str = ""
    held_until: datetime | None = None


class ModelQueueRetiredLine(BaseModel):
    """An older copy of a job that a newer line replaced."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    ticket: str
    newer: str
    reason: str


class ModelQueueStoredLines(BaseModel):
    """How many lines were new to the queue, and each older copy retired."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    added: int = Field(ge=0)
    #: The lines of the load that have a stored document.
    stored_names: tuple[str, ...] = ()
    retired: tuple[ModelQueueRetiredLine, ...] = ()
