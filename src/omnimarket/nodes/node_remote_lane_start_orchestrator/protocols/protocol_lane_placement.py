# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The placement step of a lane start: choose a host, or none, for one request."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.remote_lane_placement.model_remote_lane_placement import (
    ModelRemoteLanePlacementRequest,
    ModelRemoteLanePlacementResult,
)


class LanePlacementStep(Protocol):
    def handle(
        self, request: ModelRemoteLanePlacementRequest
    ) -> ModelRemoteLanePlacementResult: ...


__all__ = ["LanePlacementStep"]
