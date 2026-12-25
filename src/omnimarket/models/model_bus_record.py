# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One record read from an event bus, and the place in a topic partition a read continues from."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelBusPosition(BaseModel):
    """The next offset to read in one partition of one topic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(min_length=1)
    partition: int = Field(ge=0)
    offset: int = Field(ge=0)


class ModelBusRecord(BaseModel):
    """A record as the bus holds it: its place, its key and value bytes and its headers in wire order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    partition: int
    offset: int
    key: bytes | None
    value: bytes
    headers: tuple[tuple[str, bytes], ...] = ()


__all__ = ["ModelBusPosition", "ModelBusRecord"]
