# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The completed events of the lab alarm delivery since a stamp, read by position: no group, no commit (OMN-26619)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
from importlib import resources
from pathlib import Path
from typing import cast

import yaml
from omnibase_infra.topics.topic_namespace import apply_topic_namespace

from omnimarket.handlers.bus_record_reader_kafka import (
    KafkaBusRecordReader,
    ProtocolOffsetConsumer,
)
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus
from omnimarket.protocols.protocol_bus_record_reader import BusReadUnavailableError

_BUDGET_S = 30.0


def completed_topic() -> str:
    """The completed topic as the delivery node's own contract declares it."""
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_lab_alarm_deliver_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return str(contract["topics"]["delivery_completed"])


async def read_topic_since(
    consumer_factory: Callable[[], ProtocolOffsetConsumer],
    topic: str,
    since: datetime,
) -> tuple[bytes, ...]:
    """The record bodies from ``since`` on. A topic the broker does not show this login is unreadable.

    The record reader itself reads such a topic as empty, which here would report zero failures.
    """
    consumer = consumer_factory()
    try:
        await consumer.start()
        listed = await consumer.topics()
    finally:
        await consumer.stop()
    if apply_topic_namespace(topic) not in listed:
        raise BusReadUnavailableError(
            f"topic {topic} is not on the broker, or this login may not see it"
        )
    records = await KafkaBusRecordReader(consumer_factory).read_since(topic, since)
    return tuple(record.value for record in records)


def read_delivery_results(
    since: datetime, *, bus_lane: str, workspace_root: Path
) -> tuple[bytes, ...]:
    """``read_topic_since`` for the completed topic on a declared bus lane."""
    topic = completed_topic()

    async def read() -> tuple[bytes, ...]:
        from omnibase_infra.event_bus.kafka_transport import create_offset_consumer

        async with asyncio.timeout(_BUDGET_S):
            async with open_lane_bus(
                bus="kafka",
                lane=bus_lane,
                kafka_bootstrap=None,
                root=workspace_root,
            ) as bus:
                factory = cast(
                    "Callable[[], ProtocolOffsetConsumer]",
                    partial(create_offset_consumer, bus.config),
                )
                return await read_topic_since(factory, topic, since)

    # The tick may itself run on an event loop, which refuses a second one in its thread.
    with ThreadPoolExecutor(max_workers=1) as own:
        return own.submit(asyncio.run, read()).result()


__all__ = ["completed_topic", "read_delivery_results", "read_topic_since"]
