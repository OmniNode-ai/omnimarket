# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings, the request, the published row and the result of one publishing pass."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelConcordRowPublishSettings(BaseModel):
    """Where the store is and where its rows go; a setting, never a file edit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    store_id: str = Field(min_length=1)
    """The name of the store. It keys the read position and the event ids, so it outlives a move of the file."""
    store_path: str = Field(min_length=1)
    position_path: str = Field(min_length=1)
    bus: Literal["kafka", "inmemory"]
    bus_lane: str | None = None
    kafka_bootstrap: str | None = None
    workspace_root: str | None = None
    """The root holding the lane declaration; unset, the lane resolver finds the declared one itself."""


class ModelConcordRowPublishRequest(BaseModel):
    """One pass over the store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    store_id: str = Field(min_length=1)


class ModelConcordRowEvent(BaseModel):
    """One row of the store with every column it holds, so no text is cut."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: UUID
    store_id: str
    row_kind: Literal["work", "message"]
    table: str
    row_key: str
    row: dict[str, str | int | float | None]
    observed_at: datetime


class ModelConcordRowPublishResult(BaseModel):
    """What one pass did. A refused row is one the bus would not take for its size; it is read again next pass."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    store_id: str
    published: int
    refused: int
    refused_rows: tuple[str, ...] = ()


__all__ = [
    "ModelConcordRowEvent",
    "ModelConcordRowPublishRequest",
    "ModelConcordRowPublishResult",
    "ModelConcordRowPublishSettings",
]
