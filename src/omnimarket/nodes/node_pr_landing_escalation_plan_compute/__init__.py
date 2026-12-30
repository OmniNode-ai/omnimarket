# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""PR landing escalation plan compute: the escalation stage of each spent PR, its delivery rows and the release of
a misparked cause.

``HandlerPrLandingEscalationPlan``, ``HandlerPrLandingEscalationDeliver`` and ``HandlerPrLandingMisparkedRelease``
each handle ``handle(request) -> result`` (definition-B). The worker start is the spawn node's and the close
operation is the close node's; this node plans them and records their rows.
"""

from omnimarket.nodes.node_pr_landing_escalation_plan_compute.handlers.handler_landing_blocked_head import (
    HandlerLandingBlockedHead,
)
from omnimarket.nodes.node_pr_landing_escalation_plan_compute.handlers.handler_pr_landing_escalation_plan import (
    HandlerPrLandingEscalationDeliver,
    HandlerPrLandingEscalationPlan,
    HandlerPrLandingMisparkedRelease,
)


class NodePrLandingEscalationPlanCompute(HandlerPrLandingEscalationPlan):
    """ONEX entry-point wrapper for HandlerPrLandingEscalationPlan."""


__all__ = [
    "HandlerLandingBlockedHead",
    "HandlerPrLandingEscalationDeliver",
    "HandlerPrLandingEscalationPlan",
    "HandlerPrLandingMisparkedRelease",
    "NodePrLandingEscalationPlanCompute",
]
