# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How far the settings store's writer is behind, read from its consumer group's offsets and their times (OMN-24052)."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from aiokafka.structs import TopicPartition

from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus

# What one reading may take: three broker requests.
_BUDGET_S = 30.0


def writer_group(*, environment: str, instance: str) -> tuple[str, str]:
    """The consumer group of the store's writer and the topic it reads, from the writer's own contract, so a new contract
    version never leaves a reading on a group nobody holds."""
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_projection_overlay_store")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    version = ".".join(str(v) for v in contract["contract_version"].values())
    # OMN-26635: the store also subscribes its write command, so it is attached at boot; loads arrive on its one event topic.
    (topic,) = [
        name
        for name in contract["event_bus"]["subscribe_topics"]
        if name.split(".")[1] == "evt"
    ]
    group = f"{environment}.omnimarket.{contract['name']}.consume.{version}.__i.{instance}.__t.{topic}"
    return group, str(topic)


async def records_behind(
    consumer: Any, partition: TopicPartition, now: datetime, bound_s: int
) -> tuple[int, int]:
    """How many records the group has not taken, and how many of them were written more than ``bound_s`` ago.

    Read from offsets and their times alone: a host's login may describe the writer's topic and not read it."""
    consumer.assign([partition])
    committed = await consumer.committed(partition)
    if committed is None:
        raise LookupError(f"the group holds no offset on {partition.topic}")
    end = (await consumer.end_offsets([partition]))[partition]
    cut = int((now.timestamp() - bound_s) * 1000)
    found = (await consumer.offsets_for_times({partition: cut}))[partition]
    first_within_bound = end if found is None else found.offset
    return max(0, end - committed), max(0, first_within_bound - committed)


def writer_wait(
    now: datetime,
    bound_s: int,
    *,
    bus_lane: str,
    environment: str,
    instance: str,
    workspace_root: Path,
) -> tuple[int, int]:
    """``records_behind`` for the store's writer on a declared bus lane. Joins no group."""
    group, topic = writer_group(environment=environment, instance=instance)

    async def read() -> tuple[int, int]:
        from omnibase_infra.event_bus.kafka_transport import create_offset_consumer

        async with asyncio.timeout(_BUDGET_S):
            async with open_lane_bus(
                bus="kafka",
                lane=bus_lane,
                kafka_bootstrap=None,
                root=workspace_root,
            ) as bus:
                consumer = create_offset_consumer(bus.config, group)
                try:
                    await consumer.start()
                    return await records_behind(
                        consumer, TopicPartition(topic, 0), now, bound_s
                    )
                finally:
                    await consumer.stop()

    # The tick may itself run on an event loop, which refuses a second one in its thread.
    with ThreadPoolExecutor(max_workers=1) as own:
        return own.submit(asyncio.run, read()).result()


__all__ = ["records_behind", "writer_group", "writer_wait"]
