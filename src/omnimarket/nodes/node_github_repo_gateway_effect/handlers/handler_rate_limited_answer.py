# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed answer for a read GitHub's quota refused."""

from omnimarket.models.github_landing.model_transport_error import (
    GitHubRateLimitedError,
)
from omnimarket.models.model_github_gateway_io import (
    ModelGithubGatewayRequest,
    ModelRateLimitedResult,
)
from omnimarket.nodes.node_github_repo_gateway_effect.models.model_rate_limited_question import (
    ModelRateLimitedQuestion,
)


class HandlerRateLimitedAnswer:
    """Say which read was refused and when to try again."""

    def handle(self, question: ModelRateLimitedQuestion) -> ModelRateLimitedResult:
        return self.rate_limited_result(question.request, question.error)

    @staticmethod
    def rate_limited_result(
        request: ModelGithubGatewayRequest, error: GitHubRateLimitedError
    ) -> ModelRateLimitedResult:
        """The typed answer for a read GitHub's quota refused (OMN-26674)."""
        return ModelRateLimitedResult(
            http_status=error.http_status,
            requested_operation=request.operation.value,
            repo=request.repo,
            retry_after_seconds=error.retry_after_seconds,
            remaining=error.remaining,
            detail=str(error),
        )
