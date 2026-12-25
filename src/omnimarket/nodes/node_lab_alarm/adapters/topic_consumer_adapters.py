# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which consumer groups hold members assigned to one topic (OMN-27589).

Admin reads only: the group listing, as node_consumer_group_guard_effect lists states, then a describe of the
owner's groups on the topic that are not empty. Nothing joins, commits or writes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_consumer_live import (
    ModelTopicConsumers,
    ModelTopicGroupReading,
)
from omnimarket.nodes.node_lab_alarm.protocols import TopicConsumersUnreadableError

_NO_MEMBERS = frozenset({"EMPTY", "DEAD"})


def _state_name(state: object) -> str:
    return str(getattr(state, "name", state)).rsplit(".", 1)[-1].upper()


class KafkaTopicConsumers:
    """The broker's groups and their members' assignments, through the confluent admin client."""

    def __init__(
        self,
        client_config: Callable[[], Mapping[str, str]],
        *,
        timeout_seconds: float,
        admin_factory: Callable[[dict[str, str]], Any] | None = None,
    ) -> None:
        self._client_config = client_config
        self._timeout = timeout_seconds
        self._admin_factory = admin_factory

    def read(self, topic: str, owner: str) -> ModelTopicConsumers:
        try:
            return self._read(topic, owner)
        except Exception as exc:  # classify by type, never echo str(exc)
            raise TopicConsumersUnreadableError(
                f"unreadable ({type(exc).__name__})"
            ) from None

    def _read(self, topic: str, owner: str) -> ModelTopicConsumers:
        from confluent_kafka.admin import AdminClient

        admin = (self._admin_factory or AdminClient)(dict(self._client_config()))
        listing = admin.list_consumer_groups(request_timeout=self._timeout).result(
            timeout=self._timeout
        )
        if listing.errors:
            # A partial listing under-counts, so it can prove no absence.
            raise RuntimeError("broker group listing incomplete")
        # A runtime group id names its service and node and ends in its topic (omnibase_infra util_consumer_group),
        # so only the owner's groups are described and the login needs no right over any other group.
        occupied = [
            g.group_id
            for g in listing.valid
            if f".{owner}.consume." in g.group_id
            and g.group_id.endswith(f".__t.{topic}")
            and _state_name(g.state) not in _NO_MEMBERS
        ]
        groups: list[ModelTopicGroupReading] = []
        if occupied:
            described = admin.describe_consumer_groups(
                occupied, request_timeout=self._timeout
            )
            for group_id, future in described.items():
                group = future.result(timeout=self._timeout)
                members = list(group.members)
                groups.append(
                    ModelTopicGroupReading(
                        group=group_id,
                        state=_state_name(group.state),
                        members=len(members),
                        topic_members=sum(
                            any(
                                tp.topic == topic
                                for tp in m.assignment.topic_partitions
                            )
                            for m in members
                        ),
                    )
                )
        return ModelTopicConsumers(listed=len(listing.valid), groups=tuple(groups))


class InMemoryTopicConsumers:
    """Fixed readings; ``unreadable`` set makes every read fail."""

    def __init__(
        self,
        groups: tuple[ModelTopicGroupReading, ...],
        *,
        listed: int,
        unreadable: str = "",
    ) -> None:
        self.groups = groups
        self.listed = listed
        self.unreadable = unreadable

    def read(self, topic: str, owner: str) -> ModelTopicConsumers:
        if self.unreadable:
            raise TopicConsumersUnreadableError(self.unreadable)
        return ModelTopicConsumers(listed=self.listed, groups=self.groups)


__all__ = ["InMemoryTopicConsumers", "KafkaTopicConsumers"]
