# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared shapes of the lab broker's hook event intake (read by the hook and delegation forwarders)."""

from __future__ import annotations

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


__all__ = ["ModelSourceRead", "ModelSourceRecord"]
