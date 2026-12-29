# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Group-less, commit-free broker read: records per topic and live groups (OMN-19513)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from omnimarket.nodes.node_projection_freshness_alert_effect.models.model_table_silence import (
    ModelBrokerDemand,
)

if TYPE_CHECKING:
    from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

_LIVE_STATES = frozenset({"STABLE", "PREPARING_REBALANCING", "COMPLETING_REBALANCING"})
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_ONE_MILLISECOND = timedelta(milliseconds=1)


async def records_between(
    consumer: Any,
    partitions_by_topic: Mapping[str, tuple[int, ...]],
    since: datetime,
    until: datetime,
) -> dict[str, int]:
    """Records on each topic written from ``since`` up to ``until``."""
    from aiokafka import TopicPartition

    counts = dict.fromkeys(partitions_by_topic, 0)
    partitions = [
        TopicPartition(topic, partition)
        for topic, found in sorted(partitions_by_topic.items())
        for partition in found
    ]
    if not partitions:
        return counts
    consumer.assign(partitions)
    ends = await consumer.end_offsets(partitions)
    first = await consumer.offsets_for_times(
        dict.fromkeys(partitions, (since - _EPOCH) // _ONE_MILLISECOND)
    )
    after = await consumer.offsets_for_times(
        dict.fromkeys(partitions, (until - _EPOCH) // _ONE_MILLISECOND)
    )
    for p in partitions:
        start = ends[p] if first[p] is None else first[p].offset
        stop = ends[p] if after[p] is None else after[p].offset
        counts[p.topic] += max(0, stop - start)
    return counts


def _topics_and_groups(
    config: ModelKafkaEventBusConfig,
    topics: frozenset[str],
    names: frozenset[str],
    timeout_seconds: int,
) -> tuple[dict[str, tuple[int, ...]], tuple[str, ...]]:
    """Each topic's partitions (none when absent) and the live groups named for a writer.

    A group-less aiokafka consumer does not know a topic it never tracked, and
    aiokafka's group description does not decode every broker's reply, so both
    listings come from confluent_kafka.
    """
    from confluent_kafka.admin import AdminClient
    from omnibase_infra.event_bus.kafka_auth import (
        build_confluent_auth_config,
    )

    admin = AdminClient(
        {
            "bootstrap.servers": config.bootstrap_servers,
            **build_confluent_auth_config(config),
        }
    )
    metadata = admin.list_topics(timeout=timeout_seconds).topics
    partitions: dict[str, tuple[int, ...]] = {}
    for topic in topics:
        found = metadata.get(topic)
        if found is not None and found.error is not None:
            raise RuntimeError(f"the broker could not describe {topic}")
        partitions[topic] = () if found is None else tuple(sorted(found.partitions))
    listing = admin.list_consumer_groups(request_timeout=timeout_seconds).result(
        timeout=timeout_seconds
    )
    if listing.errors:
        raise RuntimeError("the broker's consumer group listing is incomplete")
    live = tuple(
        group.group_id
        for group in listing.valid
        if str(getattr(group.state, "name", group.state)).upper() in _LIVE_STATES
        and any(f".{name}." in f".{group.group_id}." for name in names)
    )
    return partitions, live


def read_broker_demand(
    *,
    topics: frozenset[str],
    consumer_names: frozenset[str],
    since: datetime,
    until: datetime,
    timeout_seconds: int,
) -> ModelBrokerDemand:
    """Read on a private event loop, because the tick may already run on one."""
    from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

    # The platform's own bus configuration, the one the runtime connects with.
    config = ModelKafkaEventBusConfig.default()

    async def read() -> ModelBrokerDemand:
        from omnibase_infra.event_bus.kafka_transport import create_offset_consumer

        async with asyncio.timeout(timeout_seconds):
            partitions, live = await asyncio.to_thread(
                _topics_and_groups, config, topics, consumer_names, timeout_seconds
            )
            consumer = create_offset_consumer(config)
            try:
                await consumer.start()
                records = await records_between(consumer, partitions, since, until)
            finally:
                await consumer.stop()
            return ModelBrokerDemand(records_by_topic=records, live_groups=live)

    with ThreadPoolExecutor() as own:
        return own.submit(asyncio.run, read()).result()


__all__ = ["read_broker_demand", "records_between"]
