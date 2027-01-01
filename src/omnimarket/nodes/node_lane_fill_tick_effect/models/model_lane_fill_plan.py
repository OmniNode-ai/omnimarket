# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request of the fill tick's plan step."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, InstanceOf

from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    ModelLaneRows,
)


class ModelLaneFillPlanRequest(BaseModel):
    """The lines a pass may lease, and the lanes it read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    room: int = Field(ge=0)
    lanes: InstanceOf[ModelLaneRows]
