# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One changed-paths read and the transport that answers it."""

from typing import Any

from pydantic import BaseModel, ConfigDict, SkipValidation

from omnimarket.models.model_github_gateway_io import ModelGithubGatewayRequest


class ModelChangedPathsQuestion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    request: ModelGithubGatewayRequest
    transport: SkipValidation[Any]
