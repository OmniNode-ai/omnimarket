# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Node entry point for the workflow-lane orphan-CLAIM judge (OMN-19998)."""

from __future__ import annotations

from omnimarket.nodes.node_workflow_lane_orphan_claim_compute.handlers.handler_workflow_lane_orphan_claim import (
    HandlerWorkflowLaneOrphanClaim,
)


class NodeWorkflowLaneOrphanClaimCompute(HandlerWorkflowLaneOrphanClaim):
    """ONEX entry-point wrapper for HandlerWorkflowLaneOrphanClaim."""


__all__ = ["NodeWorkflowLaneOrphanClaimCompute"]
