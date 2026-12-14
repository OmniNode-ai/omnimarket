# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed store boundary used by the APR form and orchestrators."""

from typing import Protocol, runtime_checkable

from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
    ModelAgentPerformanceReviewStoreRequest,
    ModelAgentPerformanceReviewStoreResult,
)


@runtime_checkable
class ProtocolAgentPerformanceReviewStore(Protocol):
    def handle(
        self, request: ModelAgentPerformanceReviewStoreRequest
    ) -> ModelAgentPerformanceReviewStoreResult: ...

    def close(self) -> None: ...
