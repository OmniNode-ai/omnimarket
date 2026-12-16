# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed form-host boundary used by the APR orchestrators."""

from typing import Protocol, runtime_checkable

from omnimarket.models.agent_performance_review.model_agent_performance_review_form_entry import (
    ModelAgentPerformanceReviewFormRequest,
    ModelAgentPerformanceReviewFormResult,
)


@runtime_checkable
class ProtocolAgentPerformanceReviewFormHost(Protocol):
    def handle(
        self, request: ModelAgentPerformanceReviewFormRequest
    ) -> ModelAgentPerformanceReviewFormResult: ...
