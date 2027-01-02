# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A line of the lane queue that a pass left unplaced."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelLaneQueueUnplaced(BaseModel):
    """A P0 line the pass left unplaced, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    reason: str


__all__ = ["ModelLaneQueueUnplaced"]
