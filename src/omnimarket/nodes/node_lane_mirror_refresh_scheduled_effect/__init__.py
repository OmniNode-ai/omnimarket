# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab lane refresh scheduled effect node (OMN-17541)."""

from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.handlers.handler_lane_refresh_schedule import (
    HandlerLaneRefreshTick,
)


class NodeLabLaneRefreshScheduledEffect(HandlerLaneRefreshTick):
    """The node form of the lab lane refresh tick handler."""


__all__: list[str] = ["NodeLabLaneRefreshScheduledEffect"]
