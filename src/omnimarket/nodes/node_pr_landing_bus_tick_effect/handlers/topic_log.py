# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The topic log port of the bus tick: the end of a topic read with no consumer group, and an append (OMN-19998).

The tick's lease table, its state and its unanswered requests are all folds over the newest records of
a topic. A fold needs the records in offset order and nothing else: no consumer group is joined, no
offset is committed, and two hosts that read the same records compute the same answer.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict


class ModelTopicLogRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    partition: int
    offset: int
    timestamp: datetime
    key: str
    value: bytes


class ModelTopicTail(BaseModel):
    """The newest records of a topic, by partition then offset.

    ``truncated`` names the partitions that hold older records than the ones returned.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    records: tuple[ModelTopicLogRecord, ...] = ()
    truncated: frozenset[int] = frozenset()

    def keyed(self, key: str) -> tuple[ModelTopicLogRecord, ...]:
        return tuple(record for record in self.records if record.key == key)


class ProtocolTopicLog(Protocol):
    def tail(self, topic: str, max_records: int) -> ModelTopicTail:
        """The newest ``max_records`` of each partition of ``topic``, read to the log end."""
        ...

    def append(self, topic: str, key: str, value: bytes) -> None:
        """Append one record and return once the broker acknowledged it; a refusal raises."""
        ...


class InMemoryTopicLog:
    """One partition per topic, in memory. The default, and the log the tests share between hosts."""

    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))
        self._topics: dict[str, list[ModelTopicLogRecord]] = {}

    def tail(self, topic: str, max_records: int) -> ModelTopicTail:
        records = self._topics.get(topic, [])
        return ModelTopicTail(
            records=tuple(records[-max_records:]),
            truncated=frozenset({0}) if len(records) > max_records else frozenset(),
        )

    def append(self, topic: str, key: str, value: bytes) -> None:
        records = self._topics.setdefault(topic, [])
        records.append(
            ModelTopicLogRecord(
                partition=0,
                offset=len(records),
                timestamp=self._clock(),
                key=key,
                value=value,
            )
        )

    def expire(self, topic: str) -> None:
        """Drop every record of ``topic``, as the broker does when the topic's retention has passed."""
        self._topics.pop(topic, None)

    def records(self, topic: str) -> tuple[ModelTopicLogRecord, ...]:
        return tuple(self._topics.get(topic, []))


__all__: list[str] = [
    "InMemoryTopicLog",
    "ModelTopicLogRecord",
    "ModelTopicTail",
    "ProtocolTopicLog",
]
