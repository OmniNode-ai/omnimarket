# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build the store effect from its explicit settings and clock."""

from omnibase_spi.protocols.core.protocol_clock import ProtocolClock

from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.handler_store import (
    HandlerAgentPerformanceReviewStore,
)


def build_handler(
    *, overlay: ModelAgentPerformanceReviewStoreOverlay, clock: ProtocolClock
) -> HandlerAgentPerformanceReviewStore:
    return HandlerAgentPerformanceReviewStore(overlay=overlay, clock=clock)
