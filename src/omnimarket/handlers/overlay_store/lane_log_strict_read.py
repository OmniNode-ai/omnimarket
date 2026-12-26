# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A read of every record a lane's topic keeps, complete or refused (OMN-28562).

For a reader whose answer is a permission: the general readers pass over what they cannot read and keep what they
folded, which is right for a setting and wrong here. Nothing is kept between two reads and no group is joined.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, cast

from omnibase_infra.topics.topic_namespace import apply_topic_namespace

from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root

if TYPE_CHECKING:
    from aiokafka.structs import TopicPartition

    from omnimarket.handlers.bus_record_reader_kafka import ProtocolOffsetConsumer
    from omnimarket.models.overlay_store import ModelOverlayStoreLoadOverlay


class StrictReadUnreadError(RuntimeError):
    """The approval was not proven read; the message is the reason."""


@contextlib.asynccontextmanager
async def open_lane_consumers(
    overlay: ModelOverlayStoreLoadOverlay,
) -> AsyncIterator[Callable[[], ProtocolOffsetConsumer]]:
    """A factory of consumers with no group on the broker of the lane the loader's overlay names."""
    async with open_lane_bus(
        bus=overlay.bus,
        lane=None if overlay.kafka_bootstrap else overlay.bus_lane,
        kafka_bootstrap=overlay.kafka_bootstrap,
        root=workspace_root(os.environ),
    ) as bus:
        from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
        from omnibase_infra.event_bus.kafka_transport import create_offset_consumer

        if not isinstance(bus, EventBusKafka):
            raise StrictReadUnreadError("the lane's bus cannot be read by offset")
        config = bus.config
        yield lambda: cast("ProtocolOffsetConsumer", create_offset_consumer(config))


async def read_kept_records(
    consumer: ProtocolOffsetConsumer, topic: str, budget_s: float
) -> list[tuple[bytes | None, bytes]]:
    """The key and value of every record ``topic`` kept, up to the end offsets taken at the start.

    A topic that is not listed, a topic with no partition data, an end that is not reached and kept records that move
    while they are read raise :class:`StrictReadUnreadError`.
    """
    from aiokafka.structs import TopicPartition

    loop = asyncio.get_running_loop()
    deadline = loop.time() + budget_s
    physical = apply_topic_namespace(topic)
    # The full listing, never a lookup by name: asking a broker for a topic it does not hold can create it.
    if physical not in await consumer.topics():
        raise StrictReadUnreadError(
            f"topic {topic} is not on the broker, or this login may not see it"
        )
    # The client learns a topic's partitions once one is assigned; every topic has a partition 0.
    first = TopicPartition(physical, 0)
    consumer.assign([first])
    await consumer.end_offsets([first])
    numbers = consumer.partitions_for_topic(physical)
    if not numbers:
        raise StrictReadUnreadError(f"topic {topic}: no partition data")
    partitions = [TopicPartition(physical, number) for number in sorted(numbers)]
    consumer.assign(partitions)
    begins = dict(await consumer.beginning_offsets(partitions))
    ends = dict(await consumer.end_offsets(partitions))
    if any(p not in begins or p not in ends for p in partitions):
        raise StrictReadUnreadError(f"topic {topic}: no partition data")
    for partition in partitions:
        consumer.seek(partition, begins[partition])

    async def positions() -> dict[TopicPartition, int]:
        return {p: await consumer.position(p) for p in partitions}

    found: list[tuple[bytes | None, bytes]] = []
    at = await positions()
    while behind := [p for p in partitions if at[p] < ends[p]]:
        left_ms = max(0, int((deadline - loop.time()) * 1000))
        fetched = await consumer.getmany(*behind, timeout_ms=left_ms, max_records=None)
        found.extend(
            (item.key, item.value or b"")
            for partition, items in fetched.items()
            for item in items
            # Past the taken end is after the decision point.
            if item.offset < ends[partition]
        )
        before, at = at, await positions()
        if at == before:
            raise StrictReadUnreadError(f"topic {topic}: the end was not reached")
    if dict(await consumer.beginning_offsets(partitions)) != begins:
        raise StrictReadUnreadError(
            f"topic {topic}: the kept records moved during the read"
        )
    return found


__all__ = ["StrictReadUnreadError", "open_lane_consumers", "read_kept_records"]
