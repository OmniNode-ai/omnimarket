# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared shapes of the lab broker's hook event intake (read by the hook and delegation forwarders)."""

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


__all__ = ["ModelSourceRead", "ModelSourceRecord", "ProtocolHookSource"]
