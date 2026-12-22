# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_lane_settlement_compute: which lab lanes run, and the ending of each that has none (OMN-26673)."""

from omnimarket.nodes.node_lane_settlement_compute.handlers.handler_lane_settlement import (
    HandlerLaneSettlement,
)

__all__ = ["HandlerLaneSettlement", "NodeLaneSettlementCompute"]


class NodeLaneSettlementCompute(HandlerLaneSettlement):
    """ONEX entry-point wrapper for HandlerLaneSettlement."""
