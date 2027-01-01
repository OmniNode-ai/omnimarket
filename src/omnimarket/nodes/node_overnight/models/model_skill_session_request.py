# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One delegated skill session and the topics it is exchanged on."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.delegation.model_delegation_target import (
    ModelDelegationTargetRequest,
)


class ModelSkillSessionRequest(BaseModel):
    """The typed delegation request, plus where to send it and read its receipt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command_topic: str = Field(min_length=1)
    terminal_topic: str = Field(min_length=1)
    wait_seconds: float = Field(gt=0)
    delegation: ModelDelegationTargetRequest


__all__ = ["ModelSkillSessionRequest"]
