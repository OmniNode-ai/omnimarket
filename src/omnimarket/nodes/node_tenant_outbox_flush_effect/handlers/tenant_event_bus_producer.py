# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The flush's producer, over the platform bus the overlay's ``event_bus`` lane declares.

Implements ``ProtocolKafkaProducer`` for ``KafkaTenantEventPublisher`` without a raw Kafka client: each send opens the
bus through ``open_kafka_bus`` (the shared connect-with-deadline path), publishes, and closes it inside one coroutine,
because the bus's transport binding is task-bound. ``start`` and ``stop`` connect to nothing. ``send_and_wait`` returns
only after the publish returned and raises otherwise, so the handler marks a row only after an ack.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from omnibase_infra.event_bus.model_lane_client_transport import (
    ModelLaneClientTransport,
)

from omnimarket.handlers.bus_connect.open_kafka import open_kafka_bus
from omnimarket.handlers.bus_connect.policy import load_connect_policy


class EventBusProducer:
    """One send, one bus: the broker is the one ``resolve_dialable_broker`` answered for this node."""

    def __init__(self, broker: Any) -> None:
        self._broker = broker

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def send_and_wait(self, topic: str, *, value: bytes, key: bytes) -> object:
        from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka

        broker = self._broker
        transport = ModelLaneClientTransport(
            lane=broker.lane or "",
            bootstrap_servers=broker.bootstrap_servers,
            security_protocol=broker.security_protocol or "PLAINTEXT",
            sasl_mechanism=broker.sasl_mechanism,
            sasl_username=broker.sasl_username,
            sasl_password=broker.sasl_password,
            declared_in=broker.overlay_path or Path(),
        )
        async with open_kafka_bus(
            bootstrap=broker.bootstrap_servers,
            transport=transport,
            fallbacks=(),
            policy=load_connect_policy(None, broker.lane),
            make_bus=EventBusKafka.from_bootstrap,
        ) as bus:
            return await bus.publish(topic, key, value)


__all__ = ["EventBusProducer"]
