# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dead-letter reader against a consumer double that keeps aiokafka's metadata rules (OMN-22811)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from aiokafka import TopicPartition

from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers import _kafka_readers
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._kafka_readers import (
    LazyKafkaDeadLetterReader,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    DeadLetterTopicUnavailableError,
)
from omnimarket.topic_namespace import apply_topic_namespace

pytestmark = pytest.mark.unit


class _Record:
    """Mimics aiokafka ConsumerRecord with only the fields the reader touches."""

    def __init__(self, offset: int, value: bytes) -> None:
        self.offset = offset
        self.value = value


class ConsumerDouble:
    """Consumer double that mirrors aiokafka metadata semantics.

    * ``topics()`` lists topic names but does **not** populate internal metadata.
    * ``partitions_for_topic`` returns ``None`` until the topic has been assigned
      and ``end_offsets`` has been awaited (which is when aiokafka learns the
      partition layout).
    * ``assign([])`` leaves nothing assigned.
    * ``seek_to_beginning()`` with no partitions raises ``AssertionError``.
    """

    def __init__(
        self,
        held: dict[str, dict[int, tuple[int, list[bytes]]]],
        available_topics: set[str] | None = None,
    ) -> None:
        self._held = held
        self._available = available_topics or set(held.keys())
        self._assigned: set[TopicPartition] = set()
        self._known: set[str] = set()
        self._positions: dict[TopicPartition, int] = {}
        self.stopped = False

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        self.stopped = True

    async def topics(self) -> set[str]:
        return set(self._available)

    def partitions_for_topic(self, topic: str) -> set[int] | None:
        if topic not in self._known:
            return None
        if topic not in self._held:
            return None
        return set(self._held[topic].keys())

    def assign(self, partitions: list[TopicPartition]) -> None:
        self._assigned = set(partitions)

    async def seek_to_beginning(self, *partitions: TopicPartition) -> None:
        assert partitions, "No partitions are currently assigned"
        for tp in partitions:
            first_offset = self._held[tp.topic][tp.partition][0]
            self._positions[tp] = first_offset

    async def end_offsets(
        self, partitions: list[TopicPartition]
    ) -> dict[TopicPartition, int]:
        self._known |= {tp.topic for tp in self._assigned}
        result: dict[TopicPartition, int] = {}
        for tp in partitions:
            first, values = self._held[tp.topic][tp.partition]
            result[tp] = first + len(values)
        return result

    async def position(self, partition: TopicPartition) -> int:
        return self._positions[partition]

    async def getmany(
        self,
        *partitions: Any,
        timeout_ms: int,
        max_records: int | None = None,
    ) -> dict[TopicPartition, list[_Record]]:
        result: dict[TopicPartition, list[_Record]] = {}
        for tp in sorted(self._positions.keys()):
            if partitions and tp not in partitions:
                continue
            first, values = self._held[tp.topic][tp.partition]
            pos = self._positions[tp]
            offset_in_values = pos - first
            remaining = values[offset_in_values:]
            if max_records is not None:
                remaining = remaining[:max_records]
            if remaining:
                result[tp] = [_Record(pos + i, v) for i, v in enumerate(remaining)]
                self._positions[tp] = pos + len(remaining)
        return result


def _make_envelope(correlation_id: str) -> bytes:
    return json.dumps({"correlation_id": correlation_id}).encode()


async def test_read_dead_letters_filters_by_correlation_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Envelopes on two partitions are read and filtered by correlation id."""
    topic = "dlq.projection"
    ns_topic = apply_topic_namespace(topic)

    env_a = _make_envelope("cid-a")
    env_b = _make_envelope("cid-b")
    env_c = _make_envelope("cid-c")
    env_d = _make_envelope("cid-d")

    held: dict[str, dict[int, tuple[int, list[bytes]]]] = {
        ns_topic: {
            0: (0, [env_a, env_b]),
            1: (0, [env_c, env_d]),
        },
    }

    double = ConsumerDouble(held)

    async def fake_consumer(bootstrap: str) -> Any:
        return double

    monkeypatch.setattr(_kafka_readers, "_consumer", fake_consumer)
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")

    reader = LazyKafkaDeadLetterReader()
    result = await reader.read_dead_letters(topic, frozenset({"cid-a", "cid-c"}))

    assert result == [env_a, env_c]
    assert double.stopped


async def test_read_dead_letters_unknown_topic_raises_and_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A topic the broker does not list raises DeadLetterTopicUnavailableError
    and the consumer is stopped."""
    topic = "dlq.nonexistent"

    held: dict[str, dict[int, tuple[int, list[bytes]]]] = {
        "other.topic": {0: (0, [b"irrelevant"])},
    }

    double = ConsumerDouble(held, available_topics={"other.topic"})

    async def fake_consumer(bootstrap: str) -> Any:
        return double

    monkeypatch.setattr(_kafka_readers, "_consumer", fake_consumer)
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")

    reader = LazyKafkaDeadLetterReader()

    with pytest.raises(DeadLetterTopicUnavailableError):
        await reader.read_dead_letters(topic, frozenset({"cid-x"}))

    assert double.stopped


async def test_read_dead_letters_listed_topic_without_partitions_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A listed topic with no partitions is refused, never read as empty."""
    topic = "dlq.projection"
    double = ConsumerDouble({}, available_topics={apply_topic_namespace(topic)})

    async def fake_consumer(bootstrap: str) -> Any:
        return double

    async def no_offsets(partitions: list[TopicPartition]) -> dict[Any, int]:
        return {}

    monkeypatch.setattr(double, "end_offsets", no_offsets)
    monkeypatch.setattr(_kafka_readers, "_consumer", fake_consumer)
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")

    with pytest.raises(DeadLetterTopicUnavailableError):
        await LazyKafkaDeadLetterReader().read_dead_letters(topic, frozenset())

    assert double.stopped
