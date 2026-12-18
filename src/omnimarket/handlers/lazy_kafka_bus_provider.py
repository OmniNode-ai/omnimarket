# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Kafka-backed bus provider the wiring roots inject into the gateway publishers."""

from __future__ import annotations

import asyncio
import os

from omnibase_infra.enums import EnumKafkaAcks
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from omnibase_infra.event_bus.models.config.model_kafka_event_bus_config import (
    ModelKafkaEventBusConfig,
)
from omnibase_infra.protocols import ProtocolEventBusLike

from omnimarket.protocols.protocol_event_bus_provider import BusNotConfiguredError


class LazyKafkaBusProvider:
    """One lazy, shared all-replica-ack bus; a missing broker address refuses the first use."""

    def __init__(self, *, bootstrap_servers_env: str) -> None:
        self._bootstrap_servers_env = bootstrap_servers_env
        self._bus: EventBusKafka | None = None
        self._lock = asyncio.Lock()

    async def get_bus(self) -> ProtocolEventBusLike:
        async with self._lock:
            if self._bus is None:
                bootstrap = os.environ.get(self._bootstrap_servers_env, "").strip()
                if not bootstrap:
                    raise BusNotConfiguredError("broker is not configured")
                config = ModelKafkaEventBusConfig(
                    bootstrap_servers=bootstrap
                ).apply_environment_overrides()
                # An overlay cannot weaken the route's all-replica ack.
                config = config.model_copy(update={"acks": EnumKafkaAcks.ALL})
                bus = EventBusKafka(config)
                try:
                    await bus.start()
                except BaseException:
                    await bus.close()
                    raise
                self._bus = bus
            return self._bus

    async def close(self) -> None:
        async with self._lock:
            if self._bus is not None:
                await self._bus.close()
                self._bus = None


__all__: list[str] = ["LazyKafkaBusProvider"]
