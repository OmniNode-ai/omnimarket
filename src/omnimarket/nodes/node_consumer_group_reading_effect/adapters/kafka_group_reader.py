# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The broker reads behind the consumer-group reading (OMN-18505).

Read-only by construction: admin list and describe calls, and a consumer that assigns
partitions itself, never subscribes and never commits. Record values are parsed in memory
for their correlation id only and are neither kept nor returned.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any
from uuid import uuid4

from omnimarket.models.consumer_group_reading import (
    ModelGroupMember,
    ModelTopicPartitionKey,
)
from omnimarket.nodes.node_consumer_group_reading_effect.protocols import (
    DelegationRecord,
    GroupDescription,
    TopicReadRefusedError,
)


def _correlation_id(value: bytes | None) -> str | None:
    try:
        found = json.loads(value or b"")
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(found, dict):
        return None
    for holder in (found, found.get("payload")):
        if isinstance(holder, dict) and isinstance(holder.get("correlation_id"), str):
            return str(holder["correlation_id"])
    return None


def _consumer(client_config: Mapping[str, str]) -> Any:
    from confluent_kafka import Consumer

    # librdkafka requires a group id; assign() without a commit never creates the group.
    return Consumer(
        {
            **client_config,
            "group.id": f"onex-group-reading-{uuid4().hex}",
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
        }
    )


class KafkaGroupReader:
    """The reads of one bus, over confluent_kafka; its bounds come from the node contract."""

    def __init__(
        self, request_timeout_seconds: float, scan_seconds: float, poll_seconds: float
    ) -> None:
        self._poll = poll_seconds
        self._timeout = request_timeout_seconds
        self._scan = scan_seconds

    def list_groups(self, client_config: Mapping[str, str]) -> dict[str, str]:
        from confluent_kafka.admin import AdminClient

        admin = AdminClient(dict(client_config))
        listing = admin.list_consumer_groups(request_timeout=self._timeout).result(
            timeout=self._timeout
        )
        if listing.errors:
            raise RuntimeError("broker group listing incomplete")
        return {
            g.group_id: str(getattr(g.state, "name", g.state))
            .rsplit(".", 1)[-1]
            .upper()
            for g in listing.valid
        }

    def describe_group(
        self, client_config: Mapping[str, str], group: str
    ) -> GroupDescription:
        from confluent_kafka.admin import AdminClient

        admin = AdminClient(dict(client_config))
        described = admin.describe_consumer_groups(
            [group], request_timeout=self._timeout
        )[group].result(timeout=self._timeout)
        members: list[ModelGroupMember] = []
        assigned: list[ModelTopicPartitionKey] = []
        for member in described.members:
            held = sorted(
                (tp.topic, tp.partition)
                for tp in (
                    member.assignment.topic_partitions if member.assignment else []
                )
            )
            assigned.extend(
                ModelTopicPartitionKey(topic=t, partition=p) for t, p in held
            )
            members.append(
                ModelGroupMember(
                    member=member.member_id,
                    partitions=tuple(f"{t}:{p}" for t, p in held),
                )
            )
        state = str(getattr(described.state, "name", described.state))
        return GroupDescription(
            state=state.rsplit(".", 1)[-1].upper(),
            members=tuple(sorted(members, key=lambda m: m.member)),
            assigned=tuple(assigned),
        )

    def committed_offsets(
        self, client_config: Mapping[str, str], group: str
    ) -> dict[ModelTopicPartitionKey, int]:
        from confluent_kafka import ConsumerGroupTopicPartitions
        from confluent_kafka.admin import AdminClient

        admin = AdminClient(dict(client_config))
        answer = admin.list_consumer_group_offsets(
            [ConsumerGroupTopicPartitions(group)], request_timeout=self._timeout
        )[group].result(timeout=self._timeout)
        found: dict[ModelTopicPartitionKey, int] = {}
        for tp in answer.topic_partitions:
            if tp.error is not None:
                raise RuntimeError("committed offsets incomplete")
            if tp.offset >= 0:
                key = ModelTopicPartitionKey(topic=tp.topic, partition=tp.partition)
                found[key] = tp.offset
        return found

    def end_offsets(
        self, client_config: Mapping[str, str], topics: Sequence[str]
    ) -> dict[ModelTopicPartitionKey, tuple[int, int]]:
        from confluent_kafka import TopicPartition
        from confluent_kafka.admin import AdminClient

        # The class confluent_kafka.admin re-exports, from the module that types it.
        from confluent_kafka.admin._listoffsets import OffsetSpec

        # earliest and latest are untyped upstream; bound to their real signature.
        earliest: Callable[[], OffsetSpec] = OffsetSpec.earliest
        latest: Callable[[], OffsetSpec] = OffsetSpec.latest

        admin = AdminClient(dict(client_config))
        metadata = admin.list_topics(timeout=self._timeout)
        partitions = [
            TopicPartition(topic, number)
            for topic in topics
            if topic in metadata.topics
            for number in metadata.topics[topic].partitions
        ]
        if not partitions:
            return {}

        def read(spec: Any) -> dict[tuple[str, int], int]:
            futures = admin.list_offsets(
                dict.fromkeys(partitions, spec), request_timeout=self._timeout
            )
            return {
                (tp.topic, tp.partition): future.result(timeout=self._timeout).offset
                for tp, future in futures.items()
            }

        lows = read(earliest())
        highs = read(latest())
        return {
            ModelTopicPartitionKey(topic=topic, partition=number): (
                lows[(topic, number)],
                high,
            )
            for (topic, number), high in highs.items()
        }

    def message_counts(
        self,
        client_config: Mapping[str, str],
        topic: str,
        boundaries: Sequence[datetime],
    ) -> list[int]:
        """Records per interval between consecutive times, from offsets alone."""
        from confluent_kafka import TopicPartition

        offsets = self.end_offsets(client_config, [topic])
        if not offsets:
            raise RuntimeError("a delegation topic is absent")
        consumer = _consumer(client_config)
        try:
            marks: list[dict[int, int]] = []
            for boundary in boundaries:
                millis = int(boundary.timestamp() * 1000)
                asked = [TopicPartition(topic, k.partition, millis) for k in offsets]
                found = consumer.offsets_for_times(asked, timeout=self._timeout)
                marks.append(
                    {
                        tp.partition: tp.offset
                        if tp.offset >= 0
                        else offsets[
                            ModelTopicPartitionKey(topic=topic, partition=tp.partition)
                        ][1]
                        for tp in found
                    }
                )
        finally:
            consumer.close()
        return [
            sum(later[p] - earlier[p] for p in earlier)
            for earlier, later in pairwise(marks)
        ]

    def delegation_records(
        self,
        client_config: Mapping[str, str],
        topics: Sequence[str],
        since: datetime,
    ) -> list[DelegationRecord]:
        from confluent_kafka import TopicPartition

        offsets = self.end_offsets(client_config, topics)
        if {key.topic for key in offsets} != set(topics):
            raise RuntimeError("a delegation topic is absent")
        consumer = _consumer(client_config)
        try:
            since_ms = int(since.timestamp() * 1000)
            asked = [TopicPartition(k.topic, k.partition, since_ms) for k in offsets]
            start: list[Any] = []
            stop: dict[tuple[str, int], int] = {}
            for tp in consumer.offsets_for_times(asked, timeout=self._timeout):
                key = ModelTopicPartitionKey(topic=tp.topic, partition=tp.partition)
                end = offsets[key][1]
                if 0 <= tp.offset < end:
                    start.append(TopicPartition(tp.topic, tp.partition, tp.offset))
                    stop[(tp.topic, tp.partition)] = end
            consumer.assign(start)
            records: list[DelegationRecord] = []
            deadline = time.monotonic() + self._scan
            while stop:
                if time.monotonic() > deadline:
                    # A partial scan would count ended runs as unfinished.
                    raise TimeoutError("delegation scan incomplete")
                for message in consumer.consume(num_messages=500, timeout=self._poll):
                    if message.error() is not None:
                        if message.error().name() == "TOPIC_AUTHORIZATION_FAILED":
                            raise TopicReadRefusedError(message.topic())
                        raise RuntimeError("delegation scan refused")
                    place = (message.topic(), message.partition())
                    if place not in stop:
                        continue
                    if message.offset() < stop[place]:
                        records.append(
                            DelegationRecord(
                                topic=place[0],
                                at=datetime.fromtimestamp(
                                    message.timestamp()[1] / 1000, tz=UTC
                                ),
                                correlation_id=_correlation_id(message.value()),
                            )
                        )
                    if message.offset() >= stop[place] - 1:
                        del stop[place]
            return records
        finally:
            consumer.close()


__all__ = ["KafkaGroupReader"]
