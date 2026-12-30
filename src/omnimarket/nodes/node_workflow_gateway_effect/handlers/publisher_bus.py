# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real publishers of the gateway's wire messages onto the event bus."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.protocols import ProtocolEventBusLike

from omnimarket.nodes.node_workflow_gateway_effect.protocols.protocol_workflow_publisher import (
    WorkflowPublishError,
)
from omnimarket.protocols.protocol_event_bus_provider import (
    BusNotConfiguredError,
    ProtocolEventBusProvider,
)


class BusWorkflowPublisher:
    """Publish a wire message through a shared event bus."""

    def __init__(self, bus: ProtocolEventBusLike) -> None:
        self._bus = bus

    async def publish(
        self,
        *,
        topic: str,
        key: str,
        wire: dict[str, Any],
    ) -> None:
        try:
            envelope: ModelEventEnvelope[object] = (
                ModelEventEnvelope.model_validate_json(json.dumps(wire))
            )
            await self._bus.publish_envelope(
                envelope=envelope, topic=topic, key=key.encode()
            )
        except Exception as exc:
            raise WorkflowPublishError(type(exc).__name__) from exc


class KafkaWorkflowPublisher:
    """Publish through the shared bus an injected provider supplies."""

    def __init__(
        self,
        *,
        bus_provider: ProtocolEventBusProvider,
        timeout_seconds: float,
    ) -> None:
        self._bus_provider = bus_provider
        self._timeout_seconds = timeout_seconds

    async def publish(
        self,
        *,
        topic: str,
        key: str,
        wire: dict[str, Any],
    ) -> None:
        try:
            async with asyncio.timeout(self._timeout_seconds):
                bus = await self._bus_provider.get_bus()
                await BusWorkflowPublisher(bus).publish(topic=topic, key=key, wire=wire)
        except WorkflowPublishError:
            raise
        except BusNotConfiguredError as exc:
            raise WorkflowPublishError(str(exc)) from exc
        except Exception as exc:
            raise WorkflowPublishError(type(exc).__name__) from exc

    async def close(self) -> None:
        await self._bus_provider.close()


__all__: list[str] = ["BusWorkflowPublisher", "KafkaWorkflowPublisher"]
