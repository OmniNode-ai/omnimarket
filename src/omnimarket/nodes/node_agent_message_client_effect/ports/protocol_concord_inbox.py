# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seam to Concord for the one agent the relay registers (OMN-17427)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_agent_message_client_effect.models.model_concord_relay import (
    ModelConcordMessage,
)


class ConcordUnavailableError(Exception):
    """Concord did not answer; nothing may be marked as relayed."""


class ConcordRecipientUnknownError(ConcordUnavailableError):
    """Concord answered, and holds no agent of the recipient's id; only that message waits."""


class ProtocolConcordInbox(Protocol):
    def register(self) -> None:
        """Register the relay's agent as a pull receiver, or refresh its lease."""
        ...

    def drain(self) -> None:
        """Acknowledge every message waiting for the agent."""
        ...

    def inbox(self, limit: int) -> tuple[ModelConcordMessage, ...]:
        """The newest ``limit`` messages the agent sent or received, oldest first; marks nothing."""
        ...

    def prompt(self, *, to: str, content: str, idempotency_key: str) -> None:
        """Send one message to ``to``; a repeat of the key sends nothing."""
        ...
