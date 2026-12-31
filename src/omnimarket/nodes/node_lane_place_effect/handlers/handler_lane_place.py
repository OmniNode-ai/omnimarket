# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One request against the shared places, for a launcher that is not the lane start node (OMN-28003)."""

from __future__ import annotations

from datetime import UTC, datetime

from omnimarket.handlers.handler_lane_places import HandlerLanePlaces
from omnimarket.handlers.node_timeouts_reader import load_node_timeouts
from omnimarket.models.lane_place.model_lane_place import (
    ModelLanePlaceRequest,
    ModelLanePlaceResult,
)

NODE = "node_lane_place_effect"


def shared_places() -> HandlerLanePlaces:
    """The places every launcher shares, on the store the deployment's overlay declares."""
    return HandlerLanePlaces(
        store=HandlerLanePlaces.declared_store,
        now=lambda: datetime.now(UTC),
        unseen_seconds=load_node_timeouts(NODE).get("place_unseen"),
    )


class HandlerLanePlace:
    """Take, give back or read a place, and record or read a lane that waits for one."""

    def handle(self, request: ModelLanePlaceRequest) -> ModelLanePlaceResult:
        return shared_places().handle(request)


__all__ = ["HandlerLanePlace"]
