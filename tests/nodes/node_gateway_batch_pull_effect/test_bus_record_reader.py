# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Kafka bus record reader against a consumer double that keeps aiokafka's rules, and the binding by bus type."""

from __future__ import annotations

from collections import namedtuple
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from aiokafka.errors import KafkaConnectionError
from aiokafka.structs import TopicPartition
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

from omnimarket.handlers.bus_record_reader_inmemory import InmemoryBusRecordReader
from omnimarket.handlers.bus_record_reader_kafka import KafkaBusRecordReader
from omnimarket.handlers.container.container_bus_record_reader import (
    UnreadableBusRecordReader,
    bind_bus_record_reader,
)
from omnimarket.models.model_bus_record import ModelBusPosition
from omnimarket.protocols.protocol_bus_record_reader import (
    BusReadUnavailableError,
    ProtocolBusRecordReader,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1
from tests.nodes.node_gateway_batch_pull_effect.fakes import SETTINGS, Bus

Fetched = namedtuple("Fetched", "offset key value headers timestamp")
At = namedtuple("At", "offset")
NOW = datetime(2026, 12, 14, tzinfo=UTC)


class Broker:
    """Partitions as ``{(topic, number): (first retained offset, [values])}``; counts the consumers it serves."""

    def __init__(self, held: dict[tuple[str, int], tuple[int, list[bytes]]]) -> None:
        self.held = {TopicPartition(*k): v for k, v in held.items()}
        self.opened = 0
        self.closed = 0
        self.asked_by_name: set[str] = set()
        self.silent = False
        self.down = False

    def consumer(self) -> Any:
        return Consumer(self)


class Consumer:
    def __init__(self, broker: Broker) -> None:
        self.broker = broker
        self.at: dict[TopicPartition, int] = {}
        self.assigned: set[str] = set()
        self.known: set[str] = set()

    async def start(self) -> None:
        self.broker.opened += 1
        if self.broker.down:
            raise KafkaConnectionError("down")

    async def stop(self) -> None:
        self.broker.closed += 1

    async def topics(self) -> set[str]:
        return {tp.topic for tp in self.broker.held}

    def partitions_for_topic(self, topic: str) -> set[int] | None:
        # aiokafka knows a topic only once it is assigned and that metadata has arrived; topics() teaches it nothing.
        if topic not in self.known:
            return None
        return {tp.partition for tp in self.broker.held if tp.topic == topic}

    def assign(self, partitions: list[TopicPartition]) -> None:
        assert partitions
        self.assigned = {tp.topic for tp in partitions}
        self.broker.asked_by_name.update(self.assigned)
        self.at = {}

    def seek(self, partition: TopicPartition, offset: int) -> None:
        self.at[partition] = offset

    async def position(self, partition: TopicPartition) -> int:
        return self.at[partition]

    async def beginning_offsets(self, tps: list[TopicPartition]) -> Any:
        return {tp: self.broker.held[tp][0] for tp in tps}

    async def end_offsets(self, tps: list[TopicPartition]) -> Any:
        self.known |= self.assigned
        return {
            tp: self.broker.held[tp][0] + len(self.broker.held[tp][1]) for tp in tps
        }

    async def offsets_for_times(self, wanted: dict[TopicPartition, int]) -> Any:
        """Record n was written n seconds after NOW."""
        answer: dict[TopicPartition, At | None] = {}
        for tp, millis in wanted.items():
            first, values = self.broker.held[tp]
            later = [
                first + n
                for n in range(len(values))
                if (NOW + timedelta(seconds=n)).timestamp() * 1000 >= millis
            ]
            answer[tp] = At(later[0]) if later else None
        return answer

    async def getmany(
        self, *partitions: Any, timeout_ms: int, max_records: int | None
    ) -> Any:
        # aiokafka starts fetching on the first call: one that does not wait gets nothing, whatever the broker holds.
        if timeout_ms == 0 or self.broker.silent:
            return {}
        left = max_records or 10**6
        found = {}
        # Partitions answer in an order of their own, not the one they were assigned in.
        for tp, offset in sorted(self.at.items(), reverse=True):
            if partitions and tp not in partitions:
                continue
            first, values = self.broker.held[tp]
            taken = values[offset - first :][:left]
            if taken:
                found[tp] = [
                    Fetched(offset + n, None, v, [("h", b"1")], 0)
                    for n, v in enumerate(taken)
                ]
                self.at[tp] = offset + len(taken)
                left -= len(taken)
        return found


async def _read(
    broker: Broker, *positions: ModelBusPosition, topics: tuple[str, ...] = ("t",)
) -> list[tuple[int, int, bytes]]:
    reader = KafkaBusRecordReader(broker.consumer)
    found = []
    async with reader.open(topics, positions) as session:
        while records := await session.poll(max_records=2, wait_s=0):
            found.extend((r.partition, r.offset, r.value) for r in records)
    return found


async def test_reads_from_the_position_and_from_the_oldest_where_there_is_none() -> (
    None
):
    broker = Broker({("t", 0): (10, [b"a", b"b", b"c"]), ("t", 1): (4, [b"d"])})
    assert await _read(broker, ModelBusPosition(topic="t", partition=0, offset=12)) == [
        (0, 12, b"c"),
        (1, 4, b"d"),
    ]
    assert (broker.opened, broker.closed) == (1, 1)


async def test_one_position_gives_one_order_whatever_order_the_partitions_answer_in() -> (
    None
):
    held = {("t", n): (0, [f"{n}a".encode(), f"{n}b".encode()]) for n in range(3)}
    reader = KafkaBusRecordReader(Broker(held).consumer)
    async with reader.open(("t",), ()) as session:
        page = await session.poll(max_records=5, wait_s=0)
    assert [r.value for r in page] == [b"0a", b"0b", b"1a", b"1b", b"2a"]


@pytest.mark.parametrize("offset", [3, 99])
async def test_a_position_the_topic_no_longer_holds_reads_from_the_oldest(
    offset: int,
) -> None:
    """Retention removed it (3) or the topic was made anew (99): records are given again, never skipped."""
    broker = Broker({("t", 0): (10, [b"a", b"b"])})
    assert await _read(
        broker, ModelBusPosition(topic="t", partition=0, offset=offset)
    ) == [(0, 10, b"a"), (0, 11, b"b")]


async def test_an_absent_topic_is_empty_is_never_asked_for_by_name_and_serves_the_wait() -> (
    None
):
    broker = Broker({("t", 0): (0, [b"a"])})
    assert await _read(broker, topics=("absent", "t")) == [(0, 0, b"a")]
    assert broker.asked_by_name == {"t"}
    reader = KafkaBusRecordReader(Broker({}).consumer)
    async with reader.open(("absent",), ()) as session:
        assert await session.poll(max_records=1, wait_s=0.01) == ()


async def test_a_broker_that_cannot_be_reached_is_unavailable_not_empty() -> None:
    broker = Broker({("t", 0): (0, [b"a"])})
    broker.down = True
    with pytest.raises(BusReadUnavailableError):
        await _read(broker)
    with pytest.raises(BusReadUnavailableError):
        await KafkaBusRecordReader(broker.consumer).read_since("t", NOW)
    assert broker.closed == broker.opened == 2


async def test_records_the_broker_holds_and_does_not_return_are_unavailable_not_empty() -> (
    None
):
    broker = Broker({("t", 0): (0, [b"a"])})
    broker.silent = True
    with pytest.raises(BusReadUnavailableError):
        await _read(broker)


async def test_read_since_returns_everything_from_the_time_to_the_end() -> None:
    many = [str(n).encode() for n in range(1200)]
    broker = Broker({("t", 0): (7, many), ("t", 1): (0, [])})
    reader = KafkaBusRecordReader(broker.consumer)
    records = await reader.read_since("t", NOW + timedelta(seconds=2))
    assert [r.value for r in records] == many[2:]
    assert await reader.read_since("t", NOW + timedelta(days=1)) == ()
    assert await reader.read_since("absent", NOW) == ()


async def test_open_since_starts_at_the_time_and_then_takes_what_is_new() -> None:
    broker = Broker({("t", 0): (7, [b"a", b"b", b"c"]), ("u", 0): (0, [])})
    reader = KafkaBusRecordReader(broker.consumer)
    async with reader.open_since(("t", "u"), NOW + timedelta(seconds=1)) as session:
        first = await session.poll(max_records=10, wait_s=0)
        assert [r.value for r in first] == [b"b", b"c"]
        broker.held[TopicPartition("u", 0)][1].append(b"later")
        later = await session.poll(max_records=10, wait_s=1)
        assert [(r.topic, r.value) for r in later] == [("u", b"later")]
    async with reader.open_since(("absent",), NOW) as session:
        assert await session.poll(max_records=1, wait_s=0.01) == ()


async def test_open_since_on_the_in_memory_bus_leaves_out_what_is_older() -> None:
    bus = await Bus().start()
    now = datetime.now(UTC)
    await bus.session(T1, "old", at=now - timedelta(seconds=60))
    await bus.session(T1, "new", at=now)
    reader = bind_bus_record_reader(bus.event_bus)
    async with reader.open_since(
        (SETTINGS.session_topic,), now - timedelta(seconds=1)
    ) as session:
        [record] = await session.poll(max_records=10, wait_s=0)
        assert b'"new"' in record.value
        assert await session.poll(max_records=10, wait_s=0) == ()


def test_the_reader_is_bound_to_the_bus_the_runtime_runs_on() -> None:
    kafka = EventBusKafka(
        config=ModelKafkaEventBusConfig(
            bootstrap_servers="broker.example.invalid:9092", environment="test"
        )
    )
    bound = {
        InmemoryBusRecordReader: EventBusInmemory(environment="t", group="g"),
        KafkaBusRecordReader: kafka,
        UnreadableBusRecordReader: object(),
    }
    for expected, bus in bound.items():
        reader = bind_bus_record_reader(bus)
        assert type(reader) is expected
        assert isinstance(reader, ProtocolBusRecordReader)
