# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dispatch a runtime request through the configured local APR installation."""

from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    ModelAgentPerformanceReviewFinishRequest,
)
from omnimarket.nodes.node_agent_performance_review_finish_orchestrator.models.model_agent_performance_review_finish import (
    ModelAgentPerformanceReviewFinishResult,
)


class HandlerLocalFinishTask:
    def handle(
        self, request: ModelAgentPerformanceReviewFinishRequest
    ) -> ModelAgentPerformanceReviewFinishResult:
        """Bind the configured providers on request, after runtime discovery."""
        from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
            build_finish,
        )

        return build_finish().handle(request)
