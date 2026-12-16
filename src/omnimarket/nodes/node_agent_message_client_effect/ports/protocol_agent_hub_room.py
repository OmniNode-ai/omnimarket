# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seam to an Agent Hub room on the same host (the relay pilot, OMN-26583)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_hub_relay import (
    ModelAgentHubRoomPage,
)


class ProtocolAgentHubRoom(Protocol):
    """Reads one room channel after a sequence number and posts a message into it."""

    def read_after(self, channel: str, since_seq: int | None) -> ModelAgentHubRoomPage:
        """The channel's messages after ``since_seq`` (all recent ones when None), oldest first."""
        ...

    def post(self, channel: str, sender: str, body: str) -> int:
        """Post ``body`` as ``sender``; the new message's sequence number."""
        ...
