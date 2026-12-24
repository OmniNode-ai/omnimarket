# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One chat call to a named endpoint: the part of the delegation call effect an agent turn uses (OMN-28238)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)


@runtime_checkable
class ProtocolAgentChatCall(Protocol):
    def call_endpoint(
        self, request: ModelLlmDelegationCallRequest, endpoint_url: str
    ) -> ModelLlmDelegationCallResult:
        """Post one call to ``endpoint_url`` and return its typed result."""
        ...
