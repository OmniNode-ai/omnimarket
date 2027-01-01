# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One refused read and GitHub's quota error."""

from pydantic import BaseModel, ConfigDict, SkipValidation

from omnimarket.models.github_landing.model_transport_error import (
    GitHubRateLimitedError,
)
from omnimarket.models.model_github_gateway_io import ModelGithubGatewayRequest


class ModelRateLimitedQuestion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)
    request: ModelGithubGatewayRequest
    error: SkipValidation[GitHubRateLimitedError]
