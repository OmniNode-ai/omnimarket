# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_lane_verdict_close_effect: a lane's superseded-draft verdict closes the pull request (OMN-27913)."""

from omnimarket.nodes.node_lane_verdict_close_effect.handlers.handler_lane_verdict_close import (
    HandlerLaneVerdictClose,
)

__all__ = ["HandlerLaneVerdictClose"]
