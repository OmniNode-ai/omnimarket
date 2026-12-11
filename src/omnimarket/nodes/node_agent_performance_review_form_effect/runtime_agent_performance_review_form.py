# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build the form-host effect from its local lifecycle dependency."""

from omnimarket.nodes.node_agent_performance_review_form_effect.handlers.handler_form_host import (
    HandlerAgentPerformanceReviewFormHost,
)
from omnimarket.protocols.protocol_agent_performance_review_form_host import (
    ProtocolAgentPerformanceReviewFormHost,
)


def build_handler(
    *, lifecycle: ProtocolAgentPerformanceReviewFormHost
) -> HandlerAgentPerformanceReviewFormHost:
    return HandlerAgentPerformanceReviewFormHost(lifecycle=lifecycle)
