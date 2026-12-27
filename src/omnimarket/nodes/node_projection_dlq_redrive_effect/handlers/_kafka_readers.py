# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The redrive's broker reads.

This node's contract declares the Kafka transport. Broker auth comes from the
shared omnibase_infra builder over the lane's standard KAFKA_* environment, so
no credential is read or named here. Both readers assign partitions and seek:
neither joins a consumer group nor commits, so no consumer offset moves.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from typing import Any

from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    DeadLetterTopicUnavailableError,
    QuarantineScanIncompleteError,
)
from omnimarket.topic_namespace import apply_topic_namespace

BOOTSTRAP_ENV = "KAFKA_BOOTSTRAP_SERVERS"
_POLL_TIMEOUT_MS = 10_000
_EMPTY_POLLS_BEFORE_STOP = 3


async def _consumer(bootstrap: str) -> Any:
    from aiokafka import AIOKafkaConsumer
    from omnibase_infra.event_bus.kafka_auth import build_aiokafka_auth_kwargs_from_env

    consumer = AIOKafkaConsumer(
        bootstrap_servers=bootstrap,
        group_id=None,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        **build_aiokafka_auth_kwargs_from_env(),
    )
    await consumer.start()
    return consumer


async def _partitions(consumer: Any, topic: str) -> list[Any]:
    """Every partition of ``topic``, after loading its metadata into the client.

    ``topics()`` lists names but the client does not keep them: it learns a
    topic's partitions once one is assigned, and an offset read of that one
    returns only after it has. Every topic has a partition 0. The listing comes
    first so that an absent topic is refused without being asked for by name.
    """
    from aiokafka import TopicPartition

    if topic in await consumer.topics():
        first = TopicPartition(topic, 0)
        consumer.assign([first])
        await consumer.end_offsets([first])
        numbers = consumer.partitions_for_topic(topic)
        if numbers:
            return [TopicPartition(topic, number) for number in sorted(numbers)]
    raise DeadLetterTopicUnavailableError(
        f"dead-letter topic {topic} has no partitions this login can read"
    )


class LazyKafkaSourceReader:
    """Reads one record by (topic, partition, offset)."""

    async def read_record(
        self, topic: str, partition: int, offset: int
    ) -> bytes | None:
        from aiokafka import TopicPartition

        consumer = await _consumer(os.environ[BOOTSTRAP_ENV])
        try:
            tp = TopicPartition(apply_topic_namespace(topic), partition)
            consumer.assign([tp])
            beginning = (await consumer.beginning_offsets([tp]))[tp]
            end = (await consumer.end_offsets([tp]))[tp]
            if not beginning <= offset < end:
                return None
            consumer.seek(tp, offset)
            batch = await consumer.getmany(
                tp, timeout_ms=_POLL_TIMEOUT_MS, max_records=1
            )
            records = batch.get(tp, [])
            if not records or records[0].offset != offset:
                return None
            value: bytes | None = records[0].value
            return value
        finally:
            await consumer.stop()


class LazyKafkaDeadLetterReader:
    """Reads every envelope on the dead-letter topic, keeping the requested ones.

    ``read_records`` streams: the quarantine topic is too large to collect.
    """

    async def read_records(
        self, dlq_topic: str
    ) -> AsyncIterator[tuple[int, int, bytes]]:

        consumer = await _consumer(os.environ[BOOTSTRAP_ENV])
        try:
            topic = apply_topic_namespace(dlq_topic)
            tps = await _partitions(consumer, topic)
            consumer.assign(tps)
            await consumer.seek_to_beginning(*tps)
            ends = await consumer.end_offsets(tps)
            pending = {tp for tp in tps if await consumer.position(tp) < ends[tp]}
            empty = 0
            while pending:
                batch = await consumer.getmany(timeout_ms=_POLL_TIMEOUT_MS)
                empty = 0 if batch else empty + 1
                if empty >= _EMPTY_POLLS_BEFORE_STOP:
                    raise QuarantineScanIncompleteError(
                        f"no records from {topic} short of its end"
                    )
                for tp, records in batch.items():
                    for record in records:
                        if record.offset < ends[tp]:
                            yield tp.partition, record.offset, record.value or b""
                    if await consumer.position(tp) >= ends[tp]:
                        pending.discard(tp)
        finally:
            await consumer.stop()

    async def read_dead_letters(
        self, dlq_topic: str, correlation_ids: frozenset[str]
    ) -> list[bytes]:

        kept: list[bytes] = []
        try:
            async for _, _, value in self.read_records(dlq_topic):
                if value and _wanted(value, correlation_ids):
                    kept.append(value)
        except QuarantineScanIncompleteError:
            pass  # this read keeps what arrived, as it did before
        return kept


def _wanted(value: bytes, correlation_ids: frozenset[str]) -> bool:
    if not correlation_ids:
        return True
    try:
        envelope = json.loads(value)
    except ValueError:
        return False
    return (
        isinstance(envelope, dict) and envelope.get("correlation_id") in correlation_ids
    )
