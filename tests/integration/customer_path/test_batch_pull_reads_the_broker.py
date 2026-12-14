# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27601: the batch pull door over a real broker that requires a login, through the bus object the runtime injects.

The node's own suite drives the same door over the in-memory bus and the Kafka reader over a consumer double. This run
puts the two together with nothing replaced: the runtime's Kafka bus publishes, the plugin binds the reader to that bus,
and the real client's offsets, partitions, timestamps and log start decide the answers.
"""

from __future__ import annotations

import pytest
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

from tests.integration.customer_path.redpanda_sasl_harness import RedpandaSasl
from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1, T2
from tests.nodes.node_gateway_batch_pull_effect.fakes import (
    OTHER_TOPIC,
    SETTINGS,
    SLUGS,
    TOPIC,
    Bus,
    door,
    pull,
)

pytestmark = [pytest.mark.integration, pytest.mark.kafka, pytest.mark.slow]


async def test_batch_pull_reads_the_runtimes_kafka_bus_from_a_cursor(
    kafka_auth_env: RedpandaSasl,
) -> None:
    broker = kafka_auth_env
    ours, theirs = (f"tenant-{SLUGS[tenant]}.{TOPIC}" for tenant in (T1, T2))
    broker.create_topic(ours, partitions=3)
    broker.create_topic(theirs)
    broker.create_topic(SETTINGS.session_topic, partitions=2)
    event_bus = EventBusKafka(
        config=ModelKafkaEventBusConfig(
            environment="test"
        ).apply_environment_overrides()
    )
    await event_bus.start()
    try:
        bus = Bus(event_bus)
        await bus.session(T1, "edge-1")
        await bus.session(T2, "edge-b")
        app = await door(bus)
        assert (await pull(app)).status == 204

        sent = [f"c{n}".encode() for n in range(6)]
        for number, value in enumerate(sent):
            await bus.send(T1, value, to="edge-1", key=str(number).encode())
            await bus.send(T1, b"sibling", to="edge-2", key=str(number).encode())
        await bus.send(T2, b"theirs", to="edge-1")

        # AC1: page by page with no wait, everything once.
        first = await pull(app, max_records=4)
        rest = await pull(app, max_records=4, cursor=first.cursor)
        assert len(first.values) == 4
        assert sorted(first.values + rest.values) == sent
        assert (await pull(app, cursor=rest.cursor)).body["records"] == []

        # AC2: a new container, reader and app give the same cursor the same records.
        assert (
            await pull(await door(bus), max_records=4, cursor=first.cursor)
        ).raw == (rest.raw)

        # AC3: the other tenant's machine is refused here, and its own token does not reach these records.
        assert (await pull(app, "edge-b")).status == 403
        other = await pull(app, "edge-b", tenant_id=T2)
        assert (other.status, other.body["records"]) == (200, [])

        # Retention passing the cursor gives the oldest retained records, not an error and not a jump to the end.
        for partition in range(3):
            _, end = broker.offsets(ours, partition)
            broker.trim_prefix(ours, end, partition)
        await bus.send(T1, b"after", to="edge-1")
        assert (await pull(app, cursor=first.cursor, wait=5)).values == [b"after"]

        # Reading a declared topic the broker does not hold did not create it.
        assert f"tenant-a.{OTHER_TOPIC}" not in broker.rpk("topic", "list").stdout
    finally:
        await event_bus.close()
