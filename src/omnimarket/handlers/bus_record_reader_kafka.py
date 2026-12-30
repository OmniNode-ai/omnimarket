# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus record reader over Kafka: partitions are assigned by hand, so no group is joined and no offset committed.

The consumer comes from the factory the binding site hands in, which is the infrastructure package's one sanctioned
construction site for a reader that keeps its own offsets, built from the runtime bus's own settings. A read opens its
consumer and closes it; nothing is held between two reads, so a restarted service answers a position exactly as before.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Protocol

from aiokafka.errors import KafkaError
from aiokafka.structs import TopicPartition
from omnibase_infra.topics.topic_namespace import (
    apply_topic_namespace,
    strip_topic_namespace,
)

from omnimarket.models.model_bus_record import ModelBusPosition, ModelBusRecord
from omnimarket.protocols.protocol_bus_record_reader import BusReadUnavailableError

logger = logging.getLogger(__name__)

# How long a read of records the broker says it holds may take before the read is called unavailable.
_HELD_RECORDS_TIMEOUT_S = 10.0
_READ_SINCE_CHUNK = 500


class ProtocolFetchedRecord(Protocol):
    """The fields of a fetched Kafka record the reader uses."""

    @property
    def offset(self) -> int: ...

    @property
    def key(self) -> bytes | None: ...

    @property
    def value(self) -> bytes | None: ...

    @property
    def headers(self) -> Iterable[tuple[str, bytes]]: ...

    @property
    def timestamp(self) -> int: ...


class ProtocolOffsetAtTime(Protocol):
    """The offset a time lookup answers with."""

    @property
    def offset(self) -> int: ...


class ProtocolOffsetConsumer(Protocol):
    """The calls the reader makes on an aiokafka consumer that has no group."""

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def topics(self) -> set[str]: ...

    def partitions_for_topic(self, topic: str) -> set[int] | None: ...

    def assign(self, partitions: list[TopicPartition]) -> None: ...

    def seek(self, partition: TopicPartition, offset: int) -> None: ...

    async def position(self, partition: TopicPartition) -> int: ...

    async def beginning_offsets(
        self, partitions: list[TopicPartition]
    ) -> Mapping[TopicPartition, int]: ...

    async def end_offsets(
        self, partitions: list[TopicPartition]
    ) -> Mapping[TopicPartition, int]: ...

    async def offsets_for_times(
        self, timestamps: dict[TopicPartition, int]
    ) -> Mapping[TopicPartition, ProtocolOffsetAtTime | None]: ...

    async def getmany(
        self, *partitions: TopicPartition, timeout_ms: int, max_records: int | None
    ) -> Mapping[TopicPartition, list[ProtocolFetchedRecord]]: ...


class _KafkaReadSession:
    """Reads what the broker held when the read opened, partition after partition, and only then waits for more.

    A client fetches partitions in whatever order their brokers answer. Taking them in one fixed order is what makes
    the same position give the same records in the same order. A partition with an entry in ``not_before`` gives only
    the records written at or after that time, in milliseconds.
    """

    def __init__(
        self,
        consumer: ProtocolOffsetConsumer,
        ends: Mapping[TopicPartition, int],
        not_before: Mapping[TopicPartition, int] | None = None,
    ) -> None:
        self._consumer = consumer
        self._ends = dict(ends)
        self._not_before = dict(not_before or {})
        self._left_out = 0

    async def _first_behind(self) -> TopicPartition | None:
        """The first partition holding records, as of when the read opened, that no poll has returned."""
        for partition, end in list(self._ends.items()):
            if await self._consumer.position(partition) < end:
                return partition
            del self._ends[partition]
        return None

    async def _fetch(
        self, *partitions: TopicPartition, timeout_s: float, max_records: int
    ) -> tuple[ModelBusRecord, ...]:
        fetched = await self._consumer.getmany(
            *partitions, timeout_ms=int(timeout_s * 1000), max_records=max_records
        )
        records: list[ModelBusRecord] = []
        for partition, items in fetched.items():
            not_before = self._not_before.get(partition)
            for item in items:
                if not_before is not None and item.timestamp < not_before:
                    self._left_out += 1
                    continue
                records.append(
                    ModelBusRecord(
                        topic=strip_topic_namespace(partition.topic),
                        partition=partition.partition,
                        offset=item.offset,
                        key=item.key,
                        value=item.value or b"",
                        headers=tuple(item.headers),
                    )
                )
        return tuple(records)

    async def poll(
        self, *, max_records: int, wait_s: float
    ) -> tuple[ModelBusRecord, ...]:
        held: list[ModelBusRecord] = []
        while len(held) < max_records:
            behind = await self._first_behind()
            if behind is None:
                break
            # A fetch answers later than the call that starts it, so records the broker already holds are waited for
            # even when the caller does not want to wait for new ones.
            left_out = self._left_out
            records = await self._fetch(
                behind,
                timeout_s=_HELD_RECORDS_TIMEOUT_S,
                max_records=max_records - len(held),
            )
            answered = bool(records) or self._left_out > left_out
            if not answered and await self._first_behind() == behind:
                raise BusReadUnavailableError(
                    "the broker holds records it did not return in time"
                )
            held.extend(records)
        if held:
            return tuple(held)
        return await self._fetch(timeout_s=wait_s, max_records=max_records)

    async def drain(self) -> tuple[ModelBusRecord, ...]:
        """Every record up to the ends the read opened with."""
        found: list[ModelBusRecord] = []
        while await self._first_behind() is not None:
            found.extend(await self.poll(max_records=_READ_SINCE_CHUNK, wait_s=0))
        return tuple(found)


class _NoPartitionsSession:
    """None of the topics exists; the wait is still served, so a client does not spin on the door."""

    async def poll(
        self, *, max_records: int, wait_s: float
    ) -> tuple[ModelBusRecord, ...]:
        await asyncio.sleep(wait_s)
        return ()


class KafkaBusRecordReader:
    """Reads the runtime's Kafka bus from positions the caller holds."""

    def __init__(self, consumer_factory: Callable[[], ProtocolOffsetConsumer]) -> None:
        self._consumer_factory = consumer_factory
        self._reported_absent: set[str] = set()

    @asynccontextmanager
    async def _consumer(self) -> AsyncIterator[ProtocolOffsetConsumer]:
        consumer = self._consumer_factory()
        try:
            await consumer.start()
            yield consumer
        except (KafkaError, OSError, TimeoutError) as exc:
            raise BusReadUnavailableError(
                f"the bus could not be read ({type(exc).__name__})"
            ) from exc
        finally:
            await consumer.stop()

    async def _partitions(
        self, consumer: ProtocolOffsetConsumer, topics: tuple[str, ...]
    ) -> list[TopicPartition]:
        # The full listing, never a lookup by name: asking a broker for a topic it does not hold can create it.
        listed = await consumer.topics()
        held: list[str] = []
        for topic in topics:
            physical = apply_topic_namespace(topic)
            if physical in listed:
                held.append(physical)
            elif topic not in self._reported_absent:
                self._reported_absent.add(topic)
                logger.warning(
                    "bus read: topic %s is not on the broker, or this login may not see it; it reads as empty",
                    topic,
                )
        if not held:
            return []
        # The listing is not kept by the client. It learns a topic's partitions once one is assigned, and an offset
        # read of that one returns only after it has; every topic has a partition 0.
        firsts = [TopicPartition(physical, 0) for physical in held]
        consumer.assign(firsts)
        await consumer.end_offsets(firsts)
        found: list[TopicPartition] = []
        for physical in held:
            numbers = consumer.partitions_for_topic(physical)
            if not numbers:
                raise BusReadUnavailableError(
                    f"the partitions of {physical} are unknown"
                )
            found.extend(TopicPartition(physical, number) for number in sorted(numbers))
        return found

    @asynccontextmanager
    async def open(
        self, topics: tuple[str, ...], positions: tuple[ModelBusPosition, ...]
    ) -> AsyncIterator[_KafkaReadSession | _NoPartitionsSession]:
        wanted = {(p.topic, p.partition): p.offset for p in positions}
        async with self._consumer() as consumer:
            partitions = await self._partitions(consumer, topics)
            if not partitions:
                yield _NoPartitionsSession()
                return
            consumer.assign(partitions)
            begins = await consumer.beginning_offsets(partitions)
            end_at = await consumer.end_offsets(partitions)
            ends = {partition: end_at[partition] for partition in partitions}
            for partition in partitions:
                topic = strip_topic_namespace(partition.topic)
                at = wanted.get((topic, partition.partition))
                begin, end = begins[partition], ends[partition]
                if at is not None and not begin <= at <= end:
                    logger.warning(
                        "bus read: %s[%d] no longer holds offset %d (it holds %d to %d); reading from its oldest record",
                        topic,
                        partition.partition,
                        at,
                        begin,
                        end,
                    )
                    at = None
                consumer.seek(partition, begin if at is None else at)
            yield _KafkaReadSession(consumer, ends)

    async def _seek_since(
        self,
        consumer: ProtocolOffsetConsumer,
        partitions: list[TopicPartition],
        since: datetime,
    ) -> _KafkaReadSession:
        """A read of every partition's records from ``since`` on, up to the ends the partitions have now.

        A partition the broker gives an offset for starts there. One it gives none for may still hold such records, so
        it starts at its oldest retained record and, if it holds any, the session leaves out those older than ``since``.
        """
        consumer.assign(partitions)
        end_at = await consumer.end_offsets(partitions)
        ends = {partition: end_at[partition] for partition in partitions}
        millis = int(since.timestamp() * 1000)
        starts = await consumer.offsets_for_times(dict.fromkeys(partitions, millis))
        offsets: dict[TopicPartition, int] = {}
        unanswered: list[TopicPartition] = []
        not_before: dict[TopicPartition, int] = {}
        for partition in partitions:
            at = starts.get(partition)
            if at is None:
                unanswered.append(partition)
            else:
                offsets[partition] = at.offset
        if unanswered:
            begins = await consumer.beginning_offsets(unanswered)
            for partition in unanswered:
                offsets[partition] = begins[partition]
                if begins[partition] < ends[partition]:
                    not_before[partition] = millis
        for partition in partitions:
            consumer.seek(partition, offsets[partition])
        return _KafkaReadSession(consumer, ends, not_before)

    @asynccontextmanager
    async def open_since(
        self, topics: tuple[str, ...], since: datetime
    ) -> AsyncIterator[_KafkaReadSession | _NoPartitionsSession]:
        async with self._consumer() as consumer:
            partitions = await self._partitions(consumer, topics)
            if not partitions:
                yield _NoPartitionsSession()
                return
            yield await self._seek_since(consumer, partitions, since)

    async def read_to_end(self, topic: str) -> tuple[ModelBusRecord, ...]:
        """Every record ``topic`` holds, from its oldest to the end it had when the read began.

        A topic this login cannot see is refused, not read as empty, and so is a read that cannot reach the end.
        """
        async with self._consumer() as consumer:
            partitions = await self._partitions(consumer, (topic,))
            if not partitions:
                raise BusReadUnavailableError(
                    f"topic {topic} is not on the broker, or this login may not see it"
                )
            consumer.assign(partitions)
            begins = await consumer.beginning_offsets(partitions)
            end_at = await consumer.end_offsets(partitions)
            for partition in partitions:
                consumer.seek(partition, begins[partition])
            ends = {partition: end_at[partition] for partition in partitions}
            return await _KafkaReadSession(consumer, ends).drain()

    async def read_since(
        self, topic: str, since: datetime
    ) -> tuple[ModelBusRecord, ...]:
        async with self._consumer() as consumer:
            partitions = await self._partitions(consumer, (topic,))
            if not partitions:
                return ()
            session = await self._seek_since(consumer, partitions, since)
            return await session.drain()


__all__ = ["KafkaBusRecordReader", "ProtocolOffsetConsumer"]
