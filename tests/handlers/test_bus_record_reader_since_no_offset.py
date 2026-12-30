# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A read by time on partitions for which the broker gives no offset for the time."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from aiokafka.structs import TopicPartition

from omnimarket.handlers.bus_record_reader_kafka import KafkaBusRecordReader
from tests.nodes.node_gateway_batch_pull_effect.test_bus_record_reader import (
    NOW,
    Broker,
    Consumer,
)


class NoOffsetBroker(Broker):
    """Answers no offset for a time on the partitions in ``unanswered``; fetched records carry their write time.

    Record n of a partition was written ``written[partition][n]`` seconds after NOW, or n seconds where none is given.
    """

    def __init__(
        self,
        held: dict[tuple[str, int], tuple[int, list[bytes]]],
        *,
        unanswered: tuple[tuple[str, int], ...],
        written: dict[tuple[str, int], list[int]] | None = None,
    ) -> None:
        super().__init__(held)
        self.unanswered = {TopicPartition(*k) for k in unanswered}
        self.written = {TopicPartition(*k): v for k, v in (written or {}).items()}

    def consumer(self) -> Any:
        return NoOffsetConsumer(self)


class NoOffsetConsumer(Consumer):
    broker: NoOffsetBroker

    async def offsets_for_times(self, wanted: dict[TopicPartition, int]) -> Any:
        answered = await super().offsets_for_times(wanted)
        return {
            tp: None if tp in self.broker.unanswered else answer
            for tp, answer in answered.items()
        }

    async def getmany(
        self, *partitions: Any, timeout_ms: int, max_records: int | None
    ) -> Any:
        found = await super().getmany(
            *partitions, timeout_ms=timeout_ms, max_records=max_records
        )
        return {
            tp: [
                record._replace(timestamp=self._written_ms(tp, record.offset))
                for record in records
            ]
            for tp, records in found.items()
        }

    def _written_ms(self, tp: TopicPartition, offset: int) -> int:
        n = offset - self.broker.held[tp][0]
        seconds = self.broker.written.get(tp)
        after = seconds[n] if seconds else n
        return int((NOW + timedelta(seconds=after)).timestamp() * 1000)


async def test_read_since_returns_the_records_at_and_after_the_time() -> None:
    broker = NoOffsetBroker(
        {("t", 0): (7, [b"a", b"b", b"c", b"d"])}, unanswered=(("t", 0),)
    )
    records = await KafkaBusRecordReader(broker.consumer).read_since(
        "t", NOW + timedelta(seconds=2)
    )
    assert [(r.offset, r.value) for r in records] == [(9, b"c"), (10, b"d")]


async def test_older_records_are_left_out_wherever_they_sit() -> None:
    """More older records than one fetch takes, and an older one written after a newer one."""
    values = [str(n).encode() for n in range(1200)]
    seconds = [0] * 1200
    seconds[1100] = 9
    seconds[1199] = 9
    broker = NoOffsetBroker(
        {("t", 0): (0, values)},
        unanswered=(("t", 0),),
        written={("t", 0): seconds},
    )
    records = await KafkaBusRecordReader(broker.consumer).read_since(
        "t", NOW + timedelta(seconds=9)
    )
    assert [r.value for r in records] == [b"1100", b"1199"]


@pytest.mark.parametrize("values", [[b"a", b"b"], []])
async def test_a_partition_with_nothing_at_or_after_the_time_reads_empty(
    values: list[bytes],
) -> None:
    broker = NoOffsetBroker({("t", 0): (3, values)}, unanswered=(("t", 0),))
    reader = KafkaBusRecordReader(broker.consumer)
    assert await reader.read_since("t", NOW + timedelta(days=1)) == ()


async def test_an_answered_and_an_unanswered_partition_are_read_together() -> None:
    held = {("t", 0): (0, [b"0a", b"0b"]), ("t", 1): (5, [b"1a", b"1b"])}
    broker = NoOffsetBroker(held, unanswered=(("t", 1),))
    records = await KafkaBusRecordReader(broker.consumer).read_since(
        "t", NOW + timedelta(seconds=1)
    )
    assert [r.value for r in records] == [b"0b", b"1b"]


async def test_open_since_returns_the_records_from_the_time_and_then_what_is_new() -> (
    None
):
    broker = NoOffsetBroker(
        {("t", 0): (0, [b"a", b"b", b"c", b"d", b"e"])}, unanswered=(("t", 0),)
    )
    reader = KafkaBusRecordReader(broker.consumer)
    async with reader.open_since(("t",), NOW + timedelta(seconds=3)) as session:
        first = await session.poll(max_records=1, wait_s=0)
        second = await session.poll(max_records=10, wait_s=0)
        broker.held[TopicPartition("t", 0)][1].append(b"later")
        later = await session.poll(max_records=10, wait_s=1)
    assert [r.value for r in (*first, *second, *later)] == [b"d", b"e", b"later"]
