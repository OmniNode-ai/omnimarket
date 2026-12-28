# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work queue's typed entry: how many keys are in each state."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelFloorQueueCensusRequest(BaseModel):
    """Ask for the queue's census."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelFloorQueueCensus(BaseModel):
    """How many queued keys are in each state."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    counts: dict[str, int]
