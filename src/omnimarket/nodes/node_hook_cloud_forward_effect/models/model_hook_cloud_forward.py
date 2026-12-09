# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed shapes of the lab hook forwarder (OMN-27000 phase 2)."""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field


class ModelSourceRecord(BaseModel):
    """One record of the lab broker's hook event topic, value unchanged."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    partition: int = Field(ge=0)
    offset: int = Field(ge=0)
    timestamp_ms: int
    value: bytes


class ModelSourceRead(BaseModel):
    """What one intake read returned: the records, and the next offset of each partition."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    records: tuple[ModelSourceRecord, ...] = ()
    next_offsets: dict[int, int] = Field(default_factory=dict)
    lag: int = 0


class ModelHookCloudForwardOutcome(BaseModel):
    """One forwarder tick: what it read, kept, released, pruned and sent, and the door's last answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    route: str
    state: str
    read: int = 0
    kept: int = 0
    unreadable: int = 0
    released: int = 0
    pruned: int = 0
    held: int = 0
    sent: int = 0
    parked: int = 0
    outbox: int = 0
    lag: int = 0
    status: int | None = None
    detail: str = ""
    sent_keys: tuple[str, ...] = ()


class ProtocolHookSource(Protocol):
    """Reads the lab broker's hook event topic from the given offsets (``None``: from ``start_ms``)."""

    def read(
        self,
        topic: str,
        positions: dict[int, int] | None,
        start_ms: int,
        max_records: int,
    ) -> ModelSourceRead:
        """Read up to max_records from the topic at the saved positions or from start_ms."""


__all__ = [
    "ModelHookCloudForwardOutcome",
    "ModelSourceRead",
    "ModelSourceRecord",
    "ProtocolHookSource",
]
