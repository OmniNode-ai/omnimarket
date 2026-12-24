# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read position kept between runs."""

from pydantic import BaseModel, ConfigDict, Field


class ModelHermesCursor(BaseModel):
    """Message ids only; no conversation text is kept."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scanned_to: int = Field(default=0, ge=0)
    sessions: dict[str, int] = Field(default_factory=dict)
    open_sessions: tuple[str, ...] = ()
