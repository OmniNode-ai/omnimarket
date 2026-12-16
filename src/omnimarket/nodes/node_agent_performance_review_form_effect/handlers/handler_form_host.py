# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed native form-host effect over an injected local lifecycle."""

from omnimarket.models.agent_performance_review.model_agent_performance_review_form_entry import (
    ModelAgentPerformanceReviewFormRequest,
    ModelAgentPerformanceReviewFormResult,
)
from omnimarket.protocols.protocol_agent_performance_review_form_host import (
    ProtocolAgentPerformanceReviewFormHost,
)


class HandlerAgentPerformanceReviewFormHost:
    def __init__(self, *, lifecycle: ProtocolAgentPerformanceReviewFormHost) -> None:
        self._lifecycle = lifecycle

    def handle(
        self, request: ModelAgentPerformanceReviewFormRequest
    ) -> ModelAgentPerformanceReviewFormResult:
        return self._lifecycle.handle(request)
