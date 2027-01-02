# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read-only consumer-group reading of node_consumer_group_reading_effect (OMN-18505)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from omnimarket.models.consumer_group_reading import (
    ModelConsumerGroupReading,
    ModelConsumerGroupReadingRequest,
    ModelGroupMember,
    ModelTopicPartitionKey,
)
from omnimarket.nodes.node_consumer_group_reading_effect import runtime_group_reading
from omnimarket.nodes.node_consumer_group_reading_effect.handlers.handler_consumer_group_reading import (
    HandlerConsumerGroupReading,
    contract_delegation_topics,
)
from omnimarket.nodes.node_consumer_group_reading_effect.protocols import (
    DelegationRecord,
    GroupDescription,
    TopicReadRefusedError,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 25, 3, 30, tzinfo=UTC)


def _key(partition: int, topic: str = "t.a") -> ModelTopicPartitionKey:
    return ModelTopicPartitionKey(topic=topic, partition=partition)


class FakeReader:
    """A broker with one Stable group, one Empty group and nothing else."""

    def __init__(self) -> None:
        self.records: list[DelegationRecord] = []

    def list_groups(self, client_config: Mapping[str, str]) -> dict[str, str]:
        return {"live": "STABLE", "idle": "EMPTY"}

    def describe_group(
        self, client_config: Mapping[str, str], group: str
    ) -> GroupDescription:
        if group == "live":
            return GroupDescription(
                state="STABLE",
                members=(ModelGroupMember(member="m-1", partitions=("t.a:0",)),),
                assigned=(_key(0),),
            )
        return GroupDescription(state="EMPTY", members=(), assigned=())

    def committed_offsets(
        self, client_config: Mapping[str, str], group: str
    ) -> dict[ModelTopicPartitionKey, int]:
        return {_key(0): 7} if group == "live" else {}

    def end_offsets(
        self, client_config: Mapping[str, str], topics: Sequence[str]
    ) -> dict[ModelTopicPartitionKey, tuple[int, int]]:
        return {_key(0): (2, 10), _key(1): (0, 4)}

    def delegation_records(
        self,
        client_config: Mapping[str, str],
        topics: Sequence[str],
        since: datetime,
    ) -> list[DelegationRecord]:
        return [r for r in self.records if r.topic in topics]

    def message_counts(
        self,
        client_config: Mapping[str, str],
        topic: str,
        boundaries: Sequence[datetime],
    ) -> list[int]:
        return [5] * (len(boundaries) - 1)


def _resolver(lane: str) -> tuple[str, str, dict[str, str]]:
    return "broker-address", "local", {"sasl.password": "s3cret-value"}


def _read(reader: FakeReader, **fields: object) -> ModelConsumerGroupReading:
    handler = runtime_group_reading.create_container(reader, _resolver).get_service(
        HandlerConsumerGroupReading
    )
    request = ModelConsumerGroupReadingRequest.model_validate(
        {"bus_lane": "dev", "as_of": NOW, **fields}
    )
    return asyncio.run(handler.handle(request))


def test_group_state_members_and_lag_per_partition() -> None:
    result = _read(FakeReader(), groups=("live",))
    assert result.status == "OK"
    group = result.groups[0]
    assert (group.exists, group.state, group.member_count) == (True, "STABLE", 1)
    assert group.members[0].partitions == ("t.a:0",)
    lags = {
        p.partition: (p.committed_offset, p.end_offset, p.lag) for p in group.partitions
    }
    assert lags == {0: (7, 10, 3), 1: (None, 4, None)}
    assert group.total_lag == 3
    topic = result.topics[0]
    assert (topic.topic, topic.end_offset_total, topic.retained_messages) == (
        "t.a",
        14,
        12,
    )


def test_missing_group_is_distinct_from_a_dead_or_empty_one() -> None:
    result = _read(FakeReader(), groups=("nope", "idle"))
    missing, idle = result.groups
    assert (missing.exists, missing.state) == (False, "NOT_FOUND")
    assert (idle.exists, idle.state) == (True, "EMPTY")


@pytest.mark.parametrize("action", ["reset_offsets", "delete_group", "produce"])
def test_any_action_but_read_is_refused_naming_the_read_only_scope(action: str) -> None:
    with pytest.raises(ValidationError, match="read-only"):
        ModelConsumerGroupReadingRequest.model_validate(
            {"bus_lane": "dev", "groups": ("live",), "action": action}
        )


@pytest.mark.parametrize("extra", [["--delete"], ["--reset-offsets"], ["delete"]])
def test_command_line_refuses_a_mutation_naming_the_read_only_scope(
    extra: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    code = runtime_group_reading.main(["--bus-lane", "dev", "--group", "live", *extra])
    assert code == 2
    assert "read-only" in capsys.readouterr().err


def test_runs_without_a_terminal_are_counted_per_hour() -> None:
    request_topic, terminals = contract_delegation_topics()
    reader = FakeReader()
    one, two = NOW.replace(hour=1), NOW.replace(hour=2)
    reader.records = [
        DelegationRecord(request_topic, one, "a"),
        DelegationRecord(request_topic, one, "b"),
        DelegationRecord(request_topic, two, "c"),
        DelegationRecord(request_topic, two, None),
        DelegationRecord(terminals[0], two, "a"),
        DelegationRecord(terminals[-1], two, "c"),
    ]
    result = _read(reader, groups=("live",), delegation_hours=3)
    hours = {
        r.hour.hour: (r.started, r.without_terminal) for r in result.delegation_runs
    }
    assert hours == {1: (2, 1), 2: (1, 0), 3: (0, 0)}
    assert [r.finished for r in result.delegation_runs] == [0, 2, 0]
    assert result.unidentified_records == 1
    assert result.delegation_note == ""


def test_a_refused_request_topic_leaves_unfinished_runs_unreadable_not_zero() -> None:
    request_topic, _ = contract_delegation_topics()

    class Refused(FakeReader):
        def delegation_records(
            self,
            client_config: Mapping[str, str],
            topics: Sequence[str],
            since: datetime,
        ) -> list[DelegationRecord]:
            if request_topic in topics:
                raise TopicReadRefusedError(request_topic)
            return []

    result = _read(Refused(), groups=("live",), delegation_hours=2)
    assert result.status == "OK"
    assert [(r.started, r.without_terminal) for r in result.delegation_runs] == [
        (5, None),
        (5, None),
    ]
    assert "TOPIC_AUTHORIZATION_FAILED" in result.delegation_note


def test_an_unreadable_broker_is_a_failure_and_carries_no_login() -> None:
    class Broken(FakeReader):
        def list_groups(self, client_config: Mapping[str, str]) -> dict[str, str]:
            raise RuntimeError(f"refused for {client_config['sasl.password']}")

    result = _read(Broken(), groups=("live",))
    assert result.status == "FAIL"
    assert result.groups == ()
    assert result.error == "group reading unreadable: RuntimeError"
    assert "s3cret-value" not in result.model_dump_json()


def test_output_holds_no_broker_address_or_login() -> None:
    payload = json.loads(_read(FakeReader(), groups=("live",)).model_dump_json())
    text = json.dumps(payload)
    assert "broker-address" not in text
    assert "s3cret-value" not in text
