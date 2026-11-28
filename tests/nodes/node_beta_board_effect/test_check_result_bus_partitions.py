# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""beta_board: the check result topic's partitions are requested, not assumed from the topic listing (OMN-26723).

Measured on the dev broker with the h053 lane login (2026-11-28): ``consumer.topics()`` lists the probe topic and
``partitions_for_topic`` still answers None until the topic is requested from the client, so the board read every check unread.
"""

from __future__ import annotations

import sys
import types
from datetime import UTC, datetime
from typing import Any

from omnimarket.nodes.node_beta_board_effect.handlers import (
    adapter_check_result_bus as mod,
)


class _Client:
    def __init__(self, owner: _Consumer) -> None:
        self.owner = owner

    async def add_topic(self, topic: str) -> None:
        self.owner.requested.add(topic)


class _Consumer:
    def __init__(self, **_: Any) -> None:
        self.requested: set[str] = set()
        self._client = _Client(self)

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def topics(self) -> set[str]:
        return {"onex.evt.omnimarket.delegation-check-probe-completed.v1"}

    def partitions_for_topic(self, topic: str) -> set[int] | None:
        return {0} if topic in self.requested else None

    def assign(self, _: Any) -> None:
        return None

    async def end_offsets(self, tps: Any) -> dict[Any, int]:
        return dict.fromkeys(tps, 0)

    async def offsets_for_times(self, tps: Any) -> dict[Any, Any]:
        return dict.fromkeys(tps)


def test_a_listed_topic_whose_partitions_need_requesting_is_read(
    monkeypatch: Any,
) -> None:
    fake = types.ModuleType("aiokafka")
    fake.AIOKafkaConsumer = _Consumer  # type: ignore[attr-defined]
    fake.TopicPartition = lambda t, p: (t, p)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "aiokafka", fake)
    broker = types.SimpleNamespace(
        sasl_mechanism=None,
        sasl_username=None,
        sasl_password=None,
        bootstrap_servers="x:1",
        security_protocol=None,
    )
    monkeypatch.setattr(mod, "resolve_dialable_broker", lambda _node: broker)
    got = mod.KafkaCheckResultSource().read(
        "onex.evt.omnimarket.delegation-check-probe-completed.v1",
        datetime(2026, 11, 28, tzinfo=UTC),
    )
    assert got.error is None
    assert got.records == ()
