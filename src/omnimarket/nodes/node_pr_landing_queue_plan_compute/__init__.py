# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""PR landing queue plan compute: the queue jump, the red-base dequeue and the red-base gate clock of one tick.

``HandlerPrLandingQueuePlan.handle(ModelLandingQueuePlanRequest) -> ModelLandingQueuePlanResult`` (definition-B).
"""

from omnimarket.nodes.node_pr_landing_queue_plan_compute.handlers.handler_pr_landing_queue_plan import (
    HandlerPrLandingQueuePlan,
    plan_landing_queue,
)


class NodePrLandingQueuePlanCompute(HandlerPrLandingQueuePlan):
    """ONEX entry-point wrapper for HandlerPrLandingQueuePlan."""


__all__ = [
    "HandlerPrLandingQueuePlan",
    "NodePrLandingQueuePlanCompute",
    "plan_landing_queue",
]
