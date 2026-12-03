# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed event of one lane that has gone silent (OMN-19998)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelLaneStallDetected(BaseModel):
    """Published to onex.evt.omnimarket.lane-stall-detected.v1 by the lane-silence pusher.

    One event is one silent lane: the lane id, its ticket, the host it runs on, how many minutes
    it has been silent, and the text and time of its newest ledger row.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(min_length=1, max_length=200)
    ticket: str = Field(
        min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
    )
    host: str = Field(min_length=1, max_length=200)
    minutes_silent: int = Field(ge=0)
    newest_row_text: str = Field(max_length=4000)
    newest_row_at: Annotated[datetime, AwareDatetime]
