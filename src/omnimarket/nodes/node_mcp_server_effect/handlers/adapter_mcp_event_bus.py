# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``ProtocolMcpBusClient`` over the event bus the runtime hands the mount (OMN-26844).

The adapter is duck typed on the bus: it imports no bus implementation. Each reply topic is
read with ``subscribe_ungrouped``, so every server replica sees the replies to its own calls
instead of sharing them with the other replicas of one consumer group.
"""

from __future__ import annotations

from typing import Any

from omnimarket.nodes.node_mcp_server_effect.ports.protocol_mcp_bus_client import (
    MessageCallback,
    Unsubscribe,
)


class AdapterMcpEventBus:
    """Publish and subscribe through the runtime's own bus; opens no connection."""

    def __init__(self, event_bus: Any) -> None:
        missing = [
            name
            for name in ("publish", "subscribe_ungrouped")
            if not callable(getattr(event_bus, name, None))
        ]
        if missing:
            raise TypeError(
                f"MCP tool dispatch needs an event bus with {', '.join(missing)}"
            )
        self._bus = event_bus

    async def publish(self, topic: str, key: bytes | None, value: bytes) -> None:
        await self._bus.publish(topic, key, value)

    async def subscribe(self, topic: str, on_message: MessageCallback) -> Unsubscribe:
        async def deliver(message: Any) -> None:
            await on_message(message.value)

        unsubscribe: Unsubscribe = await self._bus.subscribe_ungrouped(topic, deliver)
        return unsubscribe
