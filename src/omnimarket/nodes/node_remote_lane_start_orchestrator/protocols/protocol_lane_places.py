# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shared places as the lane start node reaches them; the runtime wiring supplies them (OMN-28003)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from omnimarket.models.lane_place.model_lane_place import (
    ModelLanePlaceRequest,
    ModelLanePlaceResult,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateStore,
)


class ProtocolLanePlaces(Protocol):
    """Judge one place request over a store and a clock, and open the store the deployment declares."""

    def declared_store(
        self, echo: Callable[[str], None] = ...
    ) -> ProtocolFloorStateStore | None: ...

    def judge(
        self,
        request: ModelLanePlaceRequest,
        *,
        open_store: Callable[[], ProtocolFloorStateStore | None],
        now: Callable[[], datetime],
    ) -> ModelLanePlaceResult: ...


__all__ = ["ProtocolLanePlaces"]
