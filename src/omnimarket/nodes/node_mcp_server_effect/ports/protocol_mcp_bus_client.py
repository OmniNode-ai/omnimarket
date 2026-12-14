# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus client the MCP server dispatches through: publish a command, listen on a reply topic.

The node imports no bus implementation. The runtime (or a test) hands the dispatch handler
anything that satisfies this protocol, so the transport is a swappable client handler.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

MessageCallback = Callable[[bytes], Awaitable[None]]
Unsubscribe = Callable[[], Awaitable[None]]


class ProtocolMcpBusClient(Protocol):
    async def publish(self, topic: str, key: bytes | None, value: bytes) -> None:
        """Publish one serialized envelope on ``topic``."""
        ...

    async def subscribe(self, topic: str, on_message: MessageCallback) -> Unsubscribe:
        """Deliver every message on ``topic`` to ``on_message`` until the returned call."""
        ...
