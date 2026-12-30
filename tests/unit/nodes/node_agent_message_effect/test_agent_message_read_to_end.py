# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A read returns everything the topic held when it opened, or says it did not finish; it never answers short.

The reader used to listen for a fixed window from a fresh consumer group. The group join and one commit per record ran
the window out before the newest records arrived, and the read answered "no messages" and exited 0 (OMN-17427). The
fake below is the offset consumer the read is built on; the read above it is the production wiring of ``create_bus``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, NamedTuple

import pytest
from aiokafka.structs import TopicPartition
from omnibase_infra.event_bus import kafka_transport
from omnibase_infra.topics.topic_namespace import apply_topic_namespace

from omnimarket.enums.enum_agent_message_operation import EnumAgentMessageOperation
from omnimarket.enums.enum_agent_message_refusal import EnumAgentMessageRefusal
from omnimarket.models.agent_message.model_agent_message_request import (
    ModelAgentMessageRequest,
)
from omnimarket.models.agent_message.model_agent_message_result import (
    ModelAgentMessageResult,
)
from omnimarket.models.bus_binding.model_node_broker import ModelNodeBroker
from omnimarket.nodes.node_agent_message_effect.container import (
    container_agent_message_effect as container,
)
from omnimarket.nodes.node_agent_message_effect.handlers.handler_agent_message import (
    HandlerAgentMessage,
)
from tests.unit.nodes.node_agent_message_effect.agent_directory_fakes import (
    FakeAgentDirectory,
)
from tests.unit.nodes.node_agent_message_effect.conftest import message_fields

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.omnimarket.agent-message.v1"


class _Record(NamedTuple):
    offset: int
    key: bytes | None
    value: bytes
    headers: tuple[tuple[str, bytes], ...]


class _Log:
    """The topic as the broker holds it, and how badly it answers."""

    def __init__(self, *partitions: list[bytes]) -> None:
        self.partitions = [list(values) for values in partitions] or [[]]
        self.listed = True
        self.fetch_delay_s = 0.0
        self.stall_after: int | None = None
        self.publish_on_fetch: bytes | None = None
        self.served = 0
        self.group_ids: list[str | None] = []
        self.commits = 0


class _Consumer:
    """One record per fetch, the slowest a broker can answer and still answer."""

    def __init__(self, log: _Log, group_id: str | None) -> None:
        self._log = log
        self._positions: dict[TopicPartition, int] = {}
        log.group_ids.append(group_id)

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def commit(self, *_: Any) -> None:
        self._log.commits += 1

    async def topics(self) -> set[str]:
        return {apply_topic_namespace(TOPIC)} if self._log.listed else set()

    def partitions_for_topic(self, topic: str) -> set[int]:
        return set(range(len(self._log.partitions)))

    def assign(self, partitions: list[TopicPartition]) -> None:
        self._positions = dict.fromkeys(partitions, 0)

    def seek(self, partition: TopicPartition, offset: int) -> None:
        self._positions[partition] = offset

    async def position(self, partition: TopicPartition) -> int:
        return self._positions[partition]

    async def beginning_offsets(
        self, partitions: list[TopicPartition]
    ) -> dict[TopicPartition, int]:
        return dict.fromkeys(partitions, 0)

    async def end_offsets(
        self, partitions: list[TopicPartition]
    ) -> dict[TopicPartition, int]:
        return {p: len(self._log.partitions[p.partition]) for p in partitions}

    async def getmany(
        self, *partitions: TopicPartition, timeout_ms: int, max_records: int | None
    ) -> dict[TopicPartition, list[_Record]]:
        await asyncio.sleep(self._log.fetch_delay_s)
        if (
            self._log.stall_after is not None
            and self._log.served >= self._log.stall_after
        ):
            return {}
        for partition in partitions or tuple(self._positions):
            at = self._positions[partition]
            values = self._log.partitions[partition.partition]
            if at >= len(values):
                continue
            if self._log.publish_on_fetch is not None:
                values.append(self._log.publish_on_fetch)
            self._positions[partition] = at + 1
            self._log.served += 1
            return {partition: [_Record(at, None, values[at], ())]}
        return {}


def _value(**updates: object) -> bytes:
    return json.dumps(message_fields(**updates)).encode()


def _noise(count: int) -> list[bytes]:
    return [_value(to="lane-z", text=f"noise {n}") for n in range(count)]


def _waiting() -> list[bytes]:
    return [
        _value(text="first waiting", sent_at="2026-11-23T13:30:00+00:00"),
        _value(text="second waiting", sent_at="2026-11-23T13:31:00+00:00"),
    ]


def _read(
    log: _Log, monkeypatch: pytest.MonkeyPatch, *, budget_s: float = 30.0
) -> ModelAgentMessageResult:
    """One read through the production container, over ``log``."""
    monkeypatch.setattr(
        container,
        "resolve_declared_broker",
        lambda: ModelNodeBroker(kind="kafka", bootstrap_servers="localhost:9092"),
    )
    monkeypatch.setattr(
        kafka_transport,
        "create_offset_consumer",
        lambda _config, group_id=None: _Consumer(log, group_id),
    )
    handler = HandlerAgentMessage(
        bus_factory=container.create_bus,
        registry=FakeAgentDirectory(),
        read_budget_seconds=budget_s,
    )
    return asyncio.run(
        handler.handle(
            ModelAgentMessageRequest(
                operation=EnumAgentMessageOperation.READ, to="lane-b"
            )
        )
    )


def _assert_unfinished(result: ModelAgentMessageResult) -> None:
    assert result.accepted is False
    assert result.refusal is EnumAgentMessageRefusal.READ_FAILED
    assert "did not finish" in (result.detail or "")
    assert result.messages == ()


def test_the_newest_records_are_returned_however_slowly_the_log_arrives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = _Log([*_noise(40), *_waiting()])
    log.fetch_delay_s = 0.01

    result = _read(log, monkeypatch)

    assert result.accepted is True
    assert [m.text for m in result.messages] == ["first waiting", "second waiting"]
    assert log.served == 42


def test_every_partition_is_read_to_its_end(monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = _waiting()
    log = _Log([*_noise(3), first], [*_noise(5), second])

    result = _read(log, monkeypatch)

    assert [m.text for m in result.messages] == ["first waiting", "second waiting"]


def test_a_broker_that_stops_answering_part_way_is_not_an_empty_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = _Log([*_noise(10), *_waiting()])
    log.stall_after = 4

    _assert_unfinished(_read(log, monkeypatch))


def test_a_read_that_outlasts_its_budget_is_not_an_empty_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = _Log([*_noise(200), *_waiting()])
    log.fetch_delay_s = 0.01

    _assert_unfinished(_read(log, monkeypatch, budget_s=0.1))


def test_a_topic_the_login_cannot_see_is_not_an_empty_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = _Log(_waiting())
    log.listed = False

    _assert_unfinished(_read(log, monkeypatch))


def test_the_end_is_the_one_the_read_opened_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = _Log([*_noise(5), *_waiting()])
    log.publish_on_fetch = _value(to="lane-z", text="published during the read")

    result = _read(log, monkeypatch, budget_s=5.0)

    assert result.accepted is True
    assert len(result.messages) == 2
    assert log.served == 7


def test_a_finished_read_with_nothing_waiting_is_an_empty_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = _Log(_noise(3))

    result = _read(log, monkeypatch)

    assert result.accepted is True
    assert result.messages == ()


def test_a_read_joins_no_group_and_commits_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = _Log(_waiting())

    _read(log, monkeypatch)

    assert log.group_ids
    assert set(log.group_ids) == {None}
    assert log.commits == 0
