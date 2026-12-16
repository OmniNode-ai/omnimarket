# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dead-letter publisher of the terminal writer over the shared Kafka event bus."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from omnimarket.nodes.node_gateway_workflow_terminal_effect.protocols.protocol_gateway_terminal_store import (
    GatewayTerminalPublishError,
)
from omnimarket.protocols.protocol_event_bus_provider import (
    BusNotConfiguredError,
    ProtocolEventBusProvider,
)


class KafkaDeadLetterPublisher:
    """Dead-letter publisher over the shared bus an injected provider supplies."""

    def __init__(
        self, *, bus_provider: ProtocolEventBusProvider, timeout_seconds: float
    ) -> None:
        self._bus_provider = bus_provider
        self._timeout_seconds = timeout_seconds

    async def publish(self, *, topic: str, key: str, record: dict[str, Any]) -> None:
        try:
            async with asyncio.timeout(self._timeout_seconds):
                bus = await self._bus_provider.get_bus()
                await bus.publish(
                    topic, key.encode(), json.dumps(record, sort_keys=True).encode()
                )
        except GatewayTerminalPublishError:
            raise
        except BusNotConfiguredError as exc:
            raise GatewayTerminalPublishError(str(exc)) from exc
        except Exception as exc:
            raise GatewayTerminalPublishError(type(exc).__name__) from exc

    async def close(self) -> None:
        await self._bus_provider.close()


__all__: list[str] = ["KafkaDeadLetterPublisher"]
