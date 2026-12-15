# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""PR landing cascade-rerun plan: the reruns of a companion's dependents once it lands."""

from omnimarket.nodes.node_pr_landing_cascade_rerun_plan_compute.handlers.handler_pr_landing_cascade_rerun_plan import (
    HandlerPrLandingCascadeRerunPlan,
)


class NodePrLandingCascadeRerunPlanCompute(HandlerPrLandingCascadeRerunPlan):
    """ONEX entry-point wrapper for HandlerPrLandingCascadeRerunPlan."""


__all__ = ["HandlerPrLandingCascadeRerunPlan", "NodePrLandingCascadeRerunPlanCompute"]
