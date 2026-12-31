# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One source read once, with the time of the reading."""

from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict


class ReadingState(StrEnum):
    """One closed set of the protocol."""

    read = "read"
    not_read = "not_read"


class ModelSourceReading(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    value: str | None
    state: ReadingState
    read_at: AwareDatetime
    error: str | None
    stale: bool
