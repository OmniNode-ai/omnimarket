# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decision request: one tick plus what the projection route shows (OMN-17541)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh import (
    ModelLaneReceipt,
)


class ModelLaneRefreshDecisionRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane_id: str
    now: datetime
    receipts: tuple[ModelLaneReceipt, ...]


class ModelLaneGroundStateRequest(BaseModel):
    """The ground-state line request: the lane, its receipts and the freshly computed identity."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane_id: str
    receipts: tuple[ModelLaneReceipt, ...]
    fresh_identity_hash: str
    now: datetime
