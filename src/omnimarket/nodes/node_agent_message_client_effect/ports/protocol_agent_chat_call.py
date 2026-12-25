# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One chat call to a named endpoint: the part of the delegation call effect an agent turn uses (OMN-28238)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest


class ProtocolAgentChatResult(Protocol):
    """What a turn reads off the call's result."""

    @property
    def success(self) -> bool: ...

    @property
    def content(self) -> str | None: ...

    @property
    def failure_class(self) -> EnumDelegationFailureClass | None: ...


@runtime_checkable
class ProtocolAgentChatCall(Protocol):
    def call_endpoint(
        self, request: ModelLlmDelegationCallRequest, endpoint_url: str
    ) -> ProtocolAgentChatResult:
        """Post one call to ``endpoint_url`` and return its typed result."""
        ...
