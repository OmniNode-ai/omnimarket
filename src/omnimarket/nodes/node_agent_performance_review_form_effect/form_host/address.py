# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build the review form's IPv4 loopback address from its settings and contract."""

from urllib.parse import urlunsplit

from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormAddress,
    ModelAgentPerformanceReviewFormFacts,
    ModelAgentPerformanceReviewFormOverlay,
)


def form_address(
    settings: ModelAgentPerformanceReviewFormOverlay,
    facts: ModelAgentPerformanceReviewFormFacts,
) -> ModelAgentPerformanceReviewFormAddress:
    authority = f"{settings.bind_host}:{settings.port}"
    return ModelAgentPerformanceReviewFormAddress(
        base_url=urlunsplit(("http", authority, "", "", "")),
        review_path_prefix=facts.review_path_prefix,
    )
