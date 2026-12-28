# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which bus the alarm reads the lab alarm delivery's results from (OMN-26619)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ModelDeliveryResultsOptions(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # The declared bus lane the delivery member publishes its results on.
    bus_lane: str = Field(min_length=1)
    # The workspace root that holds the declaration of the bus lane.
    workspace_root: Path


__all__ = ["ModelDeliveryResultsOptions"]
