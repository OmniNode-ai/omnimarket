# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seams of a delegation pinned to a declared Claude API backend (OMN-27099)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.models.delegation.model_claude_api_overlay import ModelClaudeApiBackend
from omnimarket.models.model_harness_backend_call import (
    ModelHarnessBackendCallRequest,
    ModelHarnessBackendCallResult,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)


class ProtocolModelEndpointCall(Protocol):
    """The one sanctioned model caller, as a pinned call uses it."""

    def call_endpoint(
        self, request: ModelLlmDelegationCallRequest, endpoint_url: str
    ) -> ModelLlmDelegationCallResult: ...


class ProtocolClaudeApiBackendCall(Protocol):
    """Answers a pin to a declared Claude API backend."""

    def backend(self, backend_id: str | None) -> ModelClaudeApiBackend | None: ...

    async def handle(
        self, request: ModelHarnessBackendCallRequest
    ) -> ModelHarnessBackendCallResult: ...


__all__ = ["ProtocolClaudeApiBackendCall", "ProtocolModelEndpointCall"]
