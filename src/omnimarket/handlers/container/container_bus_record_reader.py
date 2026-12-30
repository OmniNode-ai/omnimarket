# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Binding site of the bus record reader: the implementation for the event bus the runtime itself runs on.

The bus is the one the kernel built and injected; the reader takes its broker and its login from that object, so a node
that reads the bus names no broker, no lane and no credential of its own.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import TYPE_CHECKING, cast

from omnimarket.handlers.bus_record_reader_inmemory import (
    InmemoryBusRecordReader,
    ProtocolEventHistory,
)
from omnimarket.models.model_bus_record import ModelBusPosition, ModelBusRecord
from omnimarket.protocols.protocol_bus_record_reader import (
    BusReadUnavailableError,
    ProtocolBusReadSession,
    ProtocolBusRecordReader,
)

if TYPE_CHECKING:
    from omnimarket.handlers.bus_record_reader_kafka import KafkaBusRecordReader


class UnreadableBusRecordReader:
    """Bound when the runtime's bus cannot be read by position: every read refuses, and the runtime still boots."""

    def __init__(self, bus_type: str) -> None:
        self._reason = f"the runtime's bus ({bus_type}) cannot be read by position"

    @asynccontextmanager
    async def open(
        self, topics: tuple[str, ...], positions: tuple[ModelBusPosition, ...]
    ) -> AsyncIterator[ProtocolBusReadSession]:
        raise BusReadUnavailableError(self._reason)
        yield  # makes this an async generator, which the context manager needs

    @asynccontextmanager
    async def open_since(
        self, topics: tuple[str, ...], since: datetime
    ) -> AsyncIterator[ProtocolBusReadSession]:
        raise BusReadUnavailableError(self._reason)
        yield  # makes this an async generator, which the context manager needs

    async def read_since(
        self, topic: str, since: datetime
    ) -> tuple[ModelBusRecord, ...]:
        raise BusReadUnavailableError(self._reason)


def bind_bus_record_reader(event_bus: object) -> ProtocolBusRecordReader:
    """The reader over ``event_bus``, the bus object the kernel injected."""
    from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka

    if isinstance(event_bus, EventBusKafka):
        from omnibase_infra.event_bus.kafka_transport import create_offset_consumer

        from omnimarket.handlers.bus_record_reader_kafka import (
            KafkaBusRecordReader,
            ProtocolOffsetConsumer,
        )

        config = event_bus.config

        def consumer() -> ProtocolOffsetConsumer:
            return cast("ProtocolOffsetConsumer", create_offset_consumer(config))

        return KafkaBusRecordReader(consumer)
    if callable(getattr(event_bus, "get_event_history", None)):
        return InmemoryBusRecordReader(cast("ProtocolEventHistory", event_bus))
    return UnreadableBusRecordReader(type(event_bus).__name__)


def log_reader_of(event_bus: object) -> tuple[ProtocolBusRecordReader, str] | None:
    """The reader by position of a bus whose log outlives this process, and the name of its broker; None for any other bus."""
    from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka

    if not isinstance(event_bus, EventBusKafka):
        return None
    return bind_bus_record_reader(event_bus), str(event_bus.config.bootstrap_servers)


def log_reader_from_environment() -> KafkaBusRecordReader:
    """A reader by position of the broker this process's own environment names, for a runtime process that was handed no
    bus object. It joins no group and commits nothing."""
    from omnibase_infra.event_bus.kafka_transport import create_offset_consumer
    from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

    from omnimarket.handlers.bus_record_reader_kafka import (
        KafkaBusRecordReader,
        ProtocolOffsetConsumer,
    )

    config = ModelKafkaEventBusConfig.default()

    def consumer() -> ProtocolOffsetConsumer:
        return cast("ProtocolOffsetConsumer", create_offset_consumer(config))

    return KafkaBusRecordReader(consumer)


__all__ = [
    "UnreadableBusRecordReader",
    "bind_bus_record_reader",
    "log_reader_from_environment",
    "log_reader_of",
]
