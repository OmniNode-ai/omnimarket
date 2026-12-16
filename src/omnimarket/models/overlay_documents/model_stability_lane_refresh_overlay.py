# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the stability lane refresh's settable keys through (OMN-27327).

The store holds only what an operator set, never the host overlay: ``serve.bus_lane`` is the one key, and the
overlay reader lays it over the file's ``serve`` block. The host's other facts stay in the overlay file. No
value is a secret.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelStabilityLaneRefreshServeSetting(BaseModel):
    """The serve keys the store may hold."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bus_lane: str | None = Field(default=None, min_length=1)


class ModelStabilityLaneRefreshSettingsOverlay(BaseModel):
    """What the store holds of node_stability_lane_refresh_effect."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    serve: ModelStabilityLaneRefreshServeSetting = Field(
        default_factory=ModelStabilityLaneRefreshServeSetting
    )


__all__: list[str] = [
    "ModelStabilityLaneRefreshServeSetting",
    "ModelStabilityLaneRefreshSettingsOverlay",
]
