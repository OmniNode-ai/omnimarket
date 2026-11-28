# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""beta_board: the check result topic is named at construction so its partitions are assigned (OMN-26723).

Measured on the dev broker with the h053 lane login (2026-11-28): ``consumer.topics()`` lists the probe topic and
``partitions_for_topic`` still answers None until the topic is requested from the client, so the board read every check unread.
"""

from __future__ import annotations

import sys
import types
from datetime import UTC, datetime
from typing import Any, NamedTuple

from omnimarket.nodes.node_beta_board_effect.handlers import (
    adapter_check_result_bus as mod,
)


class _Tp(NamedTuple):
    topic: str
    partition: int


class _Consumer:
    def __init__(self, *topics: str, **_: Any) -> None:
        self.topics = topics

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def assignment(self) -> set[Any]:
        return {_Tp(t, 0) for t in self.topics}

    async def end_offsets(self, tps: Any) -> dict[Any, int]:
        return dict.fromkeys(tps, 0)

    async def offsets_for_times(self, tps: Any) -> dict[Any, Any]:
        return dict.fromkeys(tps)


def test_a_listed_topic_whose_partitions_need_requesting_is_read(
    monkeypatch: Any,
) -> None:
    fake: Any = types.ModuleType("aiokafka")
    fake.AIOKafkaConsumer = _Consumer
    fake.TopicPartition = lambda t, p: (t, p)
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
