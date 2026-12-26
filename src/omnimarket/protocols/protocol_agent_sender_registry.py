# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sender registry every reader of the agent message topic verifies a sender against."""

from typing import Protocol

from omnimarket.models.agent_message.model_registered_agent_sender import (
    ModelRegisteredAgentSender,
)


class ProtocolAgentSenderRegistry(Protocol):
    """The sender registry and the cutover flag, both read from the settings store (never from the message)."""

    async def lookup(self, name: str) -> ModelRegisteredAgentSender | None: ...

    async def accepts_legacy(self) -> bool: ...


__all__: list[str] = ["ProtocolAgentSenderRegistry"]
