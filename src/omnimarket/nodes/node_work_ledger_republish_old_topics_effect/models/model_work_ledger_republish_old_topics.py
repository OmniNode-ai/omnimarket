# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed boundaries of the old-topic republish command (OMN-25630, L12)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_work_ledger_accepted_row import ModelAcceptedRowEvent


class ModelRepublishRequest(BaseModel):
    """The accepted-row topic read back, in offset order, to be written to the old row topics."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    events: tuple[ModelAcceptedRowEvent, ...]


class ModelRepublishedRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    row_id: str


class ModelRepublishResult(BaseModel):
    """Each distinct row went to the one old topic of its row type and version, once."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    published: tuple[ModelRepublishedRow, ...]
    duplicates_dropped: int = Field(ge=0)
    already_on_old_topics: int = Field(default=0, ge=0)


__all__: list[str] = [
    "ModelRepublishRequest",
    "ModelRepublishResult",
    "ModelRepublishedRow",
]
