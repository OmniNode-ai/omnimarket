# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The harness reply waiter leaves no consumer group behind (OMN-21996).

Each harness delegation joined the fresh group ``<prefix>-harness-<hex32>`` on the
harness-completed topic and left it Empty on the broker. A bus that offers
``subscribe_ungrouped`` is read with no group; one that does not keeps the grouped read.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from uuid import uuid4

import pytest

from tests.unit.delegation.test_harness_execute_producer_omn26220 import (
    HARNESS_BACKEND,
    HARNESS_COMPLETED_TOPIC,
    LoopbackBus,
    accepted,
    delegate,
)

pytestmark = pytest.mark.unit


class GroupCountingBus(LoopbackBus):
    """Records every consumer group a grouped subscribe would leave on a broker."""

    def __init__(self) -> None:
        super().__init__(accepted)
        self.groups: list[str] = []

    async def subscribe(
        self,
        topic: str,
        node_identity: object | None = None,
        on_message: Callable[[object], Awaitable[None]] | None = None,
        **kwargs: object,
    ) -> Callable[[], Awaitable[None]]:
        self.groups.append(str(kwargs.get("group_id")))
        return await super().subscribe(topic, node_identity, on_message, **kwargs)


class UngroupedBus(GroupCountingBus):
    """The same bus, also offering the group-less read, as the Kafka bus does."""

    def __init__(self) -> None:
        super().__init__()
        self.ungrouped_topics: list[str] = []
        self.stopped = 0

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[object], Awaitable[None]]
    ) -> Callable[[], Awaitable[None]]:
        self.ungrouped_topics.append(topic)
        inner = await LoopbackBus.subscribe(self, topic, None, on_message)

        async def stop() -> None:
            self.stopped += 1
            await inner()

        return stop


async def test_harness_reply_groups_per_call_a_hundred_calls_leave_none() -> None:
    bus = UngroupedBus()

    for _ in range(100):
        result = await delegate(bus, HARNESS_BACKEND, correlation_id=uuid4())
        assert result["status"] == "completed"

    assert bus.groups == []
    assert bus.ungrouped_topics == [HARNESS_COMPLETED_TOPIC] * 100
    assert bus.stopped == 100


async def test_harness_reply_groups_per_call_bus_without_the_read_keeps_its_group() -> (
    None
):
    bus = GroupCountingBus()
    correlation_id = uuid4()

    result = await delegate(bus, HARNESS_BACKEND, correlation_id=correlation_id)

    assert result["status"] == "completed"
    assert len(bus.groups) == 1
    assert bus.groups[0].endswith(f"-harness-{correlation_id.hex}")
