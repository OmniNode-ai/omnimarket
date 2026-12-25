# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""PR landing criteria hold: drift entries, inherited and undelivered verdicts, a pure function (OMN-27677)."""

from omnimarket.nodes.node_pr_landing_criteria_hold_compute.handlers.handler_pr_landing_criteria_hold import (
    HandlerPrLandingCriteriaHold,
)


class NodePrLandingCriteriaHoldCompute(HandlerPrLandingCriteriaHold):
    """ONEX entry-point wrapper for HandlerPrLandingCriteriaHold."""


__all__ = ["HandlerPrLandingCriteriaHold", "NodePrLandingCriteriaHoldCompute"]
