# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports of the read-only consumer-group reading (OMN-18505). No port mutates a broker."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from omnimarket.models.consumer_group_reading import (
    ModelGroupMember,
    ModelTopicPartitionKey,
)


class TopicReadRefusedError(RuntimeError):
    """The login may see the topic's offsets but the broker refused to read its records."""

    def __init__(self, topic: str) -> None:
        super().__init__(f"TOPIC_AUTHORIZATION_FAILED on {topic}")
        self.topic = topic


@dataclass(frozen=True)
class DelegationRecord:
    topic: str
    at: datetime
    correlation_id: str | None


@dataclass(frozen=True)
class GroupDescription:
    state: str
    members: tuple[ModelGroupMember, ...]
    assigned: tuple[ModelTopicPartitionKey, ...]


@runtime_checkable
class ProtocolBrokerResolver(Protocol):
    def __call__(self, lane: str) -> tuple[str, str, dict[str, str]]:
        """The lane's broker address, environment and client config."""
        ...


@runtime_checkable
class ProtocolGroupReader(Protocol):
    def list_groups(self, client_config: Mapping[str, str]) -> dict[str, str]: ...
    def describe_group(
        self, client_config: Mapping[str, str], group: str
    ) -> GroupDescription: ...
    def committed_offsets(
        self, client_config: Mapping[str, str], group: str
    ) -> dict[ModelTopicPartitionKey, int]: ...
    def end_offsets(
        self, client_config: Mapping[str, str], topics: Sequence[str]
    ) -> dict[ModelTopicPartitionKey, tuple[int, int]]: ...
    def message_counts(
        self,
        client_config: Mapping[str, str],
        topic: str,
        boundaries: Sequence[datetime],
    ) -> list[int]: ...
    def delegation_records(
        self,
        client_config: Mapping[str, str],
        topics: Sequence[str],
        since: datetime,
    ) -> list[DelegationRecord]: ...


__all__ = [
    "DelegationRecord",
    "GroupDescription",
    "ProtocolBrokerResolver",
    "ProtocolGroupReader",
    "TopicReadRefusedError",
]
