# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A settings store that stops answering is posted once, by one host, and closes its episode when it answers (OMN-24052)."""

from __future__ import annotations

from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml
from aiokafka.structs import TopicPartition

from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.settings_wait_reader import (
    groups_behind,
    records_behind,
    writer_group,
    writer_groups,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
    ModelSilentFailureAlarmRequest,
    ModelSilentFailureAlarmResult,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models.model_settings_wait_options import (
    ModelSettingsWaitOptions,
)
from tests.nodes.node_gateway_batch_pull_effect.test_bus_record_reader import (
    NOW,
    Broker,
    Consumer,
)
from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
    RECORDED,
)
from tests.nodes.node_silent_failure_alarm_effect.test_lab_wide_alarm_one_sender_omn24562 import (
    _host,
    _posts,
)

pytestmark = pytest.mark.unit

SENDER, *OTHERS = sorted(RECORDED)
BOUND_S = 150
WATCHED = ModelSettingsWaitOptions(
    bound_s=BOUND_S,
    bus_lane="dev",
    environment="local",
    instance="runtime-main",
    workspace_root=Path("workspace"),
)


def _tick(
    options: ModelSilentFailureAlarmOptions,
    at: datetime,
    wait: tuple[int, int] | Exception,
) -> ModelSilentFailureAlarmResult:
    def read(_now: datetime, bound_s: int) -> tuple[int, int]:
        assert bound_s == BOUND_S
        if isinstance(wait, Exception):
            raise wait
        return wait

    return HandlerSilentFailureAlarm(options, host_watches={}, writer_wait=read).handle(
        ModelSilentFailureAlarmRequest(now=at)
    )


def _settings_posts(channel: Path) -> list[str]:
    return [line for line in _posts(channel) if "SETTINGS STORE" in line]


def _options(
    tmp_path: Path, name: str, channel: Path
) -> ModelSilentFailureAlarmOptions:
    return _host(tmp_path, name, channel, lab_wide_sender_host=SENDER).model_copy(
        update={"settings_wait": WATCHED}
    )


def test_a_store_that_stops_answering_is_posted_once_while_it_lasts(
    tmp_path: Path,
) -> None:
    channel = tmp_path / "channel.txt"
    options = _options(tmp_path, SENDER, channel)
    results = [
        _tick(options, HOST_NOW + timedelta(minutes=5 * n), (40 + n, 12 + n))
        for n in range(12)
    ]
    (post,) = _settings_posts(channel)
    assert "40 records wait" in post
    assert "12 of them have waited longer than 150 s" in post
    assert "settings_wait=WAITING" in results[0].summary
    raised = [
        [row for row in r.rows if "class=settings-store-wait" in row] for r in results
    ]
    assert [len(rows) for rows in raised] == [1] + [0] * 11
    assert "ticket=OMN-24052" in raised[0][0]


def test_the_episode_closes_when_the_store_answers_and_the_next_one_is_posted(
    tmp_path: Path,
) -> None:
    channel = tmp_path / "channel.txt"
    options = _options(tmp_path, SENDER, channel)
    _tick(options, HOST_NOW, (40, 12))
    closed = [
        _tick(options, HOST_NOW + timedelta(minutes=5 * n), (0, 0)) for n in range(1, 7)
    ]
    assert any("resolved=settings-store-wait" in row for r in closed for row in r.rows)
    assert "settings_wait=ANSWERING" in closed[-1].summary
    _tick(options, HOST_NOW + timedelta(hours=5), (3, 3))
    assert len(_settings_posts(channel)) == 2


def test_only_the_lab_wide_sender_posts(tmp_path: Path) -> None:
    channel = tmp_path / "channel.txt"
    for name in (OTHERS[0], SENDER, OTHERS[1]):
        _tick(_options(tmp_path, name, channel), HOST_NOW, (40, 12))
    assert len(_settings_posts(channel)) == 1


def test_a_queue_nobody_could_read_is_said_and_never_posted_or_called_well(
    tmp_path: Path,
) -> None:
    channel = tmp_path / "channel.txt"
    result = _tick(
        _options(tmp_path, SENDER, channel), HOST_NOW, ConnectionError("no broker")
    )
    assert _settings_posts(channel) == []
    assert "settings_wait=UNKNOWN" in result.summary
    assert any("no broker" in w for w in result.warnings)


def test_a_host_with_no_bound_reads_nothing(tmp_path: Path) -> None:
    options = _host(tmp_path, SENDER, tmp_path / "channel.txt")
    result = _tick(options, HOST_NOW, AssertionError("never read"))
    assert "settings_wait=UNCONFIGURED" in result.summary


class _GroupConsumer(Consumer):
    """The offset consumer of a group: it also says where the group stands."""

    committed_at: int | None = None

    async def committed(self, _partition: TopicPartition) -> int | None:
        return self.committed_at


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("committed", "bound_s", "expected"),
    [(10, 150, (0, 0)), (4, 150, (6, 0)), (4, 3, (6, 3)), (0, 0, (10, 10))],
)
async def test_the_wait_is_read_from_offsets_and_their_times(
    committed: int, bound_s: int, expected: tuple[int, int]
) -> None:
    """Ten records, one a second from NOW; ten seconds later the record at offset n has waited 10 - n seconds."""
    partition = TopicPartition("t", 0)
    broker = Broker({("t", 0): (0, [b"x"] * 10)})
    consumer: Any = _GroupConsumer(broker)
    consumer.committed_at = committed
    now = NOW + timedelta(seconds=10)
    assert await records_behind(consumer, partition, now, bound_s) == expected


@pytest.mark.asyncio
async def test_a_group_that_never_committed_is_unread_not_empty() -> None:
    consumer: Any = _GroupConsumer(Broker({("t", 0): (0, [b"x"])}))
    with pytest.raises(LookupError):
        await records_behind(consumer, TopicPartition("t", 0), NOW, 1)


def test_the_group_is_the_one_the_writers_own_contract_names() -> None:
    group, topic = writer_group(environment="local", instance="runtime-main")
    assert topic == "onex.evt.omnimarket.overlay-store-loaded.v1"
    assert group == (
        "local.omnimarket.projection_overlay_store.consume.1.0.0.__i.runtime-main.__t."
        + topic
    )


def test_every_topic_the_writer_subscribes_has_its_group_watched() -> None:
    """Sets arrive on a command topic beside the loads (OMN-26635)."""
    groups = writer_groups(environment="local", instance="runtime-main")
    assert [topic for _group, topic in groups] == [
        "onex.evt.omnimarket.overlay-store-loaded.v1",
        "onex.cmd.omnimarket.overlay-store-write-requested.v1",
    ]
    assert all(group.endswith(f".__i.runtime-main.__t.{t}") for group, t in groups)


class _StartedConsumer(_GroupConsumer):
    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("commands", "committed", "expected"),
    [(3, 0, (9, 6)), (0, None, (6, 3))],
    ids=["sets-waiting", "no-set-ever-written"],
)
async def test_the_wait_adds_up_over_loads_and_set_commands(
    commands: int, committed: int | None, expected: tuple[int, int]
) -> None:
    broker = Broker({("load", 0): (0, [b"x"] * 10), ("set", 0): (0, [b"x"] * commands)})
    offsets = {"g-load": 4, "g-set": committed}

    def consumer_for(group: str) -> Any:
        consumer = _StartedConsumer(broker)
        consumer.committed_at = offsets[group]
        return consumer

    groups = (("g-load", "load"), ("g-set", "set"))
    now = NOW + timedelta(seconds=10)
    assert await groups_behind(consumer_for, groups, now, 3) == expected


def test_the_host_unit_declares_the_writer_it_watches_and_where_the_lane_is_found() -> (
    None
):
    """The first live tick read UNKNOWN: the reader was given no workspace root, so the bus lane had no declaration."""
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_host_installer_registry_units")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    unit = contract["units"]["silent-failure-alarm"]
    declared = unit["config_file"]["document"]["settings_wait"]
    assert ModelSettingsWaitOptions.model_validate(declared).bound_s == BOUND_S
    assert declared["workspace_root"] == "{registry_root}"
