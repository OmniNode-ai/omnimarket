# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host alarm reads the failed results of the lab alarm delivery and raises one alarm per cause (OMN-26619).

The delivery member is the alarm path and nothing read its own failed results: 12,859 failed in a week and nobody
heard. This alarm has its own channel sender, which does not pass through the member, so it is the second way.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.failed_delivery_reader import (
    completed_topic,
    read_topic_since,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
    ModelSilentFailureAlarmRequest,
    ModelSilentFailureAlarmResult,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models.model_delivery_results_options import (
    ModelDeliveryResultsOptions,
)
from omnimarket.protocols.protocol_bus_record_reader import BusReadUnavailableError
from tests.nodes.node_gateway_batch_pull_effect.test_bus_record_reader import (
    NOW,
    Broker,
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
READ = ModelDeliveryResultsOptions(bus_lane="dev", workspace_root=Path("workspace"))
NO_TOKEN = "channel: no token"
NO_LEDGER = "ledger: append exited 69"


def _result(failure: str = "", subject: str = "a", outcome: str = "failed") -> bytes:
    """One completed event as the runtime publishes it: the delivery result inside the envelope's payload."""
    key = f"consumer_group_lag:{subject}"
    return json.dumps(
        {
            "payload": {
                "correlation_id": f"c-{subject}",
                "condition": "consumer_group_lag",
                "outcome": outcome,
                "deliveries": [{"key": key, "failure": failure}],
                "failure": f"{key}: {failure}" if failure else "",
            }
        }
    ).encode()


class _Reader:
    def __init__(self) -> None:
        self.records: tuple[bytes, ...] | Exception = ()
        self.since: list[datetime] = []

    def __call__(self, since: datetime) -> tuple[bytes, ...]:
        self.since.append(since)
        if isinstance(self.records, Exception):
            raise self.records
        return self.records


class _Alarm:
    def __init__(self, tmp_path: Path, name: str = SENDER) -> None:
        self.channel = tmp_path / "channel.txt"
        self.options: ModelSilentFailureAlarmOptions = _host(
            tmp_path, name, self.channel, lab_wide_sender_host=SENDER
        ).model_copy(update={"delivery_results": READ})
        self.reader = _Reader()

    def tick(
        self, minutes: int, records: tuple[bytes, ...] | Exception = ()
    ) -> ModelSilentFailureAlarmResult:
        self.reader.records = records
        return HandlerSilentFailureAlarm(
            self.options, host_watches={}, delivery_reader=self.reader
        ).handle(
            ModelSilentFailureAlarmRequest(now=HOST_NOW + timedelta(minutes=minutes))
        )

    def posts(self) -> list[str]:
        return [p for p in _posts(self.channel) if "ALARM DELIVERY FAILED" in p]


def _rows(result: ModelSilentFailureAlarmResult) -> list[str]:
    return [r for r in result.rows if "failed-delivery" in r]


def test_failed_results_raise_one_alarm_per_cause_with_the_count(
    tmp_path: Path,
) -> None:
    alarm = _Alarm(tmp_path)
    result = alarm.tick(
        0,
        (
            _result(NO_TOKEN, "a"),
            _result(NO_TOKEN, "b"),
            _result(NO_TOKEN, "c"),
            _result(NO_LEDGER, "d"),
            _result(outcome="delivered", subject="e"),
        ),
    )
    posts = sorted(alarm.posts())
    assert len(posts) == 2, posts
    assert "3 results" in next(p for p in posts if NO_TOKEN in p)
    assert "1 results" in next(p for p in posts if "ledger: append exited" in p)
    assert len(_rows(result)) == 2
    assert "delivery_results=FAILING" in result.summary


def test_a_cause_is_raised_once_per_episode(tmp_path: Path) -> None:
    alarm = _Alarm(tmp_path)
    alarm.tick(0, (_result(NO_TOKEN),))
    for n in range(1, 4):
        alarm.tick(5 * n, (_result(NO_TOKEN, str(n)),))
    assert len(alarm.posts()) == 1
    closed = [alarm.tick(5 * n) for n in range(4, 8)]
    assert sum("resolved=failed-delivery" in r for t in closed for r in _rows(t)) == 1
    alarm.tick(60, (_result(NO_TOKEN),))
    assert len(alarm.posts()) == 2


def test_a_cause_that_ends_says_so_once(tmp_path: Path) -> None:
    alarm = _Alarm(tmp_path)
    alarm.tick(0, (_result(NO_TOKEN),))
    for n in range(1, 8):
        alarm.tick(5 * n)
    recovered = [p for p in _posts(alarm.channel) if "RECOVERED failed-delivery." in p]
    assert len(recovered) == 1, recovered


def test_each_tick_reads_from_the_last_one_that_could_read(tmp_path: Path) -> None:
    alarm = _Alarm(tmp_path)
    alarm.tick(0)
    alarm.tick(5, ConnectionError("no broker"))
    alarm.tick(10)
    alarm.tick(15)
    assert alarm.reader.since[1:] == [
        HOST_NOW,
        HOST_NOW,
        HOST_NOW + timedelta(minutes=10),
    ]
    assert alarm.reader.since[0] < HOST_NOW


def test_an_unread_topic_is_unread_and_never_zero_failures(tmp_path: Path) -> None:
    alarm = _Alarm(tmp_path)
    alarm.tick(0, (_result(NO_TOKEN),))
    unread = [alarm.tick(5 * n, ConnectionError("no broker")) for n in range(1, 6)]
    for result in unread:
        assert "delivery_results=UNREAD" in result.summary
        assert any("no broker" in w for w in result.warnings)
        assert not any("resolved=failed-delivery" in r for r in result.rows)
    assert len(alarm.posts()) == 1


def test_a_record_nobody_can_parse_is_unread(tmp_path: Path) -> None:
    result = _Alarm(tmp_path).tick(0, (b"not json",))
    assert "delivery_results=UNREAD" in result.summary
    assert any("1 record" in w for w in result.warnings)


def test_a_failed_result_on_the_bare_body_is_read_too(tmp_path: Path) -> None:
    alarm = _Alarm(tmp_path)
    alarm.tick(0, (json.dumps({"outcome": "failed", "failure": NO_TOKEN}).encode(),))
    (post,) = alarm.posts()
    assert NO_TOKEN in post


def test_only_the_lab_wide_sender_reads_and_posts(tmp_path: Path) -> None:
    alarm = _Alarm(tmp_path, OTHERS[0])
    result = alarm.tick(0, (_result(NO_TOKEN),))
    assert alarm.posts() == []
    assert alarm.reader.since == []
    assert "delivery_results=not-sender" in result.summary


def test_a_host_that_names_no_bus_says_so(tmp_path: Path) -> None:
    options = _host(tmp_path, SENDER, tmp_path / "channel.txt")
    result = HandlerSilentFailureAlarm(options, host_watches={}).handle(
        ModelSilentFailureAlarmRequest(now=HOST_NOW)
    )
    assert "delivery_results=UNCONFIGURED" in result.summary


def test_the_topic_is_the_one_the_delivery_contract_names() -> None:
    assert completed_topic() == "onex.evt.omnimarket.lab-alarm-delivery-completed.v1"


@pytest.mark.asyncio
async def test_a_topic_the_broker_does_not_show_is_unreadable_not_empty() -> None:
    broker = Broker({("other", 0): (0, [b"x"])})
    with pytest.raises(BusReadUnavailableError):
        await read_topic_since(broker.consumer, completed_topic(), NOW)


def test_the_installed_unit_names_the_bus_it_reads() -> None:
    contract: Any = yaml.safe_load(
        resources.files("omnimarket.nodes.node_host_installer_registry_units")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    found: list[Any] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "settings_wait" in node:
                found.append(node.get("delivery_results"))
            for value in node.values():
                walk(value)

    walk(contract)
    assert found == [{"bus_lane": "dev", "workspace_root": "{registry_root}"}]
