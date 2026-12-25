# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How far the settings store's writer is behind, read from its consumer group's offsets and their times (OMN-24052)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from aiokafka.structs import TopicPartition

from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus

# What one reading may take: three broker requests for each of the writer's topics.
_BUDGET_S = 30.0


def writer_groups(*, environment: str, instance: str) -> tuple[tuple[str, str], ...]:
    """Each consumer group of the store's writer with the topic it reads, one for every topic the writer's own contract
    subscribes (loads first, then set commands), so a new contract version never leaves a reading on a group nobody holds.
    """
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_projection_overlay_store")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    version = ".".join(str(v) for v in contract["contract_version"].values())
    prefix = f"{environment}.omnimarket.{contract['name']}.consume.{version}.__i.{instance}.__t."
    return tuple(
        (f"{prefix}{topic}", str(topic))
        for topic in contract["event_bus"]["subscribe_topics"]
    )


def writer_group(*, environment: str, instance: str) -> tuple[str, str]:
    """The writer's group on the first topic its contract subscribes, the one loads arrive on."""
    return writer_groups(environment=environment, instance=instance)[0]


async def records_behind(
    consumer: Any, partition: TopicPartition, now: datetime, bound_s: int
) -> tuple[int, int]:
    """How many records the group has not taken, and how many of them were written more than ``bound_s`` ago.

    Read from offsets and their times alone: a host's login may describe the writer's topic and not read it."""
    consumer.assign([partition])
    committed = await consumer.committed(partition)
    end = (await consumer.end_offsets([partition]))[partition]
    if committed is None:
        # A topic nothing was ever written to has no offset to commit: nothing waits on it.
        if end == 0:
            return 0, 0
        raise LookupError(f"the group holds no offset on {partition.topic}")
    cut = int((now.timestamp() - bound_s) * 1000)
    found = (await consumer.offsets_for_times({partition: cut}))[partition]
    first_within_bound = end if found is None else found.offset
    return max(0, end - committed), max(0, first_within_bound - committed)


async def groups_behind(
    consumer_for: Callable[[str], Any],
    groups: tuple[tuple[str, str], ...],
    now: datetime,
    bound_s: int,
) -> tuple[int, int]:
    """``records_behind`` added up over every ``(group, topic)``: a load and a set command both wait on the writer."""
    behind = late = 0
    for group, topic in groups:
        consumer = consumer_for(group)
        try:
            await consumer.start()
            more, more_late = await records_behind(
                consumer, TopicPartition(topic, 0), now, bound_s
            )
        finally:
            await consumer.stop()
        behind, late = behind + more, late + more_late
    return behind, late


def writer_wait(
    now: datetime,
    bound_s: int,
    *,
    bus_lane: str,
    environment: str,
    instance: str,
    workspace_root: Path,
) -> tuple[int, int]:
    """``groups_behind`` for the store's writer on a declared bus lane. Joins no group."""
    groups = writer_groups(environment=environment, instance=instance)

    async def read() -> tuple[int, int]:
        from omnibase_infra.event_bus.kafka_transport import create_offset_consumer

        async with asyncio.timeout(_BUDGET_S):
            async with open_lane_bus(
                bus="kafka",
                lane=bus_lane,
                kafka_bootstrap=None,
                root=workspace_root,
            ) as bus:
                return await groups_behind(
                    partial(create_offset_consumer, bus.config), groups, now, bound_s
                )

    # The tick may itself run on an event loop, which refuses a second one in its thread.
    with ThreadPoolExecutor(max_workers=1) as own:
        return own.submit(asyncio.run, read()).result()


__all__ = [
    "groups_behind",
    "records_behind",
    "writer_group",
    "writer_groups",
    "writer_wait",
]
