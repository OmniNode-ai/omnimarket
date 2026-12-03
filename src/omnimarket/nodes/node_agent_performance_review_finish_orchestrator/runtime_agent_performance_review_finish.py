# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Construct the finish handler from its bound dependencies."""

from __future__ import annotations

from omnibase_spi.protocols.core.protocol_clock import ProtocolClock

from omnimarket.nodes.node_agent_performance_review_finish_orchestrator.handlers.handler_finish_task import (
    HandlerAgentPerformanceReviewFinishTask,
)
from omnimarket.protocols.protocol_agent_performance_review_form_host import (
    ProtocolAgentPerformanceReviewFormHost,
)
from omnimarket.protocols.protocol_agent_performance_review_store import (
    ProtocolAgentPerformanceReviewStore,
)
from omnimarket.protocols.protocol_call_deadline import ProtocolCallDeadline


def build_handler(
    *,
    store: ProtocolAgentPerformanceReviewStore,
    form_host: ProtocolAgentPerformanceReviewFormHost,
    clock: ProtocolClock,
    deadline: ProtocolCallDeadline,
) -> HandlerAgentPerformanceReviewFinishTask:
    return HandlerAgentPerformanceReviewFinishTask(
        store=store, form_host=form_host, clock=clock, deadline=deadline
    )
