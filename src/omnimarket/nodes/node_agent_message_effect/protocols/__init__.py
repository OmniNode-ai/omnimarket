# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Effect boundaries of the agent message node."""

from typing import Protocol

from omnimarket.models.agent_message.model_agent_signing_key import (
    ModelAgentSigningKey,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    ModelSecretStoreResult,
)
from omnimarket.nodes.node_event_emit_effect import ModelEmitRequest, ModelEmitResult
from omnimarket.protocols.protocol_agent_sender_registry import (
    ProtocolAgentSenderRegistry,
)


class ProtocolAgentMessageEmitter(Protocol):
    def handle(self, request: ModelEmitRequest) -> ModelEmitResult: ...


class ProtocolAgentMessageBus(Protocol):
    async def read_to_end(self, topic: str) -> list[bytes]:
        """Every record ``topic`` held when the read began; it raises rather than return part of them."""
        ...


class ProtocolAgentSigningKeys(Protocol):
    """The signing keys this host holds, by agent name, read from the settings store."""

    async def signing_key(self, name: str) -> ModelAgentSigningKey | None: ...


class ProtocolAgentStopStore(Protocol):
    async def resolve(self, folder: str, name: str) -> ModelSecretStoreResult:
        """The store's whole answer, so "no such row" and "no answer" stay two things."""
        ...


class ProtocolAgentMessageDirectory(ProtocolAgentSenderRegistry, Protocol):
    """The sender registry of this node, and the store it reads, which also holds the stop row."""

    @property
    def store(self) -> ProtocolAgentStopStore: ...


__all__: list[str] = [
    "ProtocolAgentMessageBus",
    "ProtocolAgentMessageDirectory",
    "ProtocolAgentMessageEmitter",
    "ProtocolAgentSenderRegistry",
    "ProtocolAgentSigningKeys",
    "ProtocolAgentStopStore",
]
