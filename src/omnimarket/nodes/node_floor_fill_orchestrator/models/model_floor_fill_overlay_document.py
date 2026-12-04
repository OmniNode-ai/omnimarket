# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The complete floor-fill overlay, including the optional alarm settings."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_floor_fill_alarm_effect.models.model_floor_fill_alarm_settings import (
    ModelFloorFillAlarmSettings,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_config import (
    ModelFloorFillConfig,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_live_settings import (
    ModelFloorFillLiveSettings,
)


class ModelFloorFillOverlayDocument(BaseModel):
    """The fill and live sections, plus the alarm configuration when enabled."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    floor_fill: ModelFloorFillConfig
    floor_fill_live: ModelFloorFillLiveSettings
    floor_fill_alarm: ModelFloorFillAlarmSettings | None = None


__all__: list[str] = [
    "ModelFloorFillOverlayDocument",
]
