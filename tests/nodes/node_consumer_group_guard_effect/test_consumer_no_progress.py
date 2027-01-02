# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A consumer group that stands still with records waiting raises an alarm within 10 minutes (OMN-24939)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from confluent_kafka import TopicPartition
from confluent_kafka.admin._listoffsets import OffsetSpec

from omnimarket.models.alarm_send_receipt import ModelAlarmSendReceipt
from omnimarket.models.consumer_group_guard import (
    ModelConsumerGroupCensus,
    ModelConsumerGroupGuardRequest,
)
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.models.projection_lag.model_projection_lag_alarm import (
    ModelProjectionLagAlarmRequest,
    ModelProjectionLagReading,
)
from omnimarket.nodes.node_automation_run_observer_effect.sources.source_consumer_group import (
    ModelConsumerGroupSnapshot,
    ModelPartitionOffsets,
)
from omnimarket.nodes.node_consumer_group_guard_effect import (
    runtime_consumer_group_guard as entry,
)
from omnimarket.nodes.node_consumer_group_guard_effect.handlers import (
    handler_consumer_group_guard as guard,
)
from omnimarket.nodes.node_consumer_group_guard_effect.handlers.handler_consumer_group_guard import (
    HandlerConsumerGroupGuardEffect,
)
from omnimarket.nodes.node_lab_alarm.handlers.alarm_route import (
    load_alarm_severity_table,
)
from omnimarket.nodes.node_lab_alarm.models.model_alarm_severity import (
    EnumAlarmSeverity,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_projection_lag_alarm_compute.handlers.handler_projection_lag_alarm import (
    HandlerProjectionLagAlarm,
)

pytestmark = pytest.mark.unit

_NODES = Path(__file__).parents[3] / "src/omnimarket/nodes"
POLICY = yaml.safe_load(
    (_NODES / "node_projection_lag_alarm_compute/contract.yaml").read_text()
)["alarm_policy"]
CADENCE = yaml.safe_load(
    (_NODES / "node_consumer_group_guard_effect/contract.yaml").read_text()
)["schedule"]["cadence"]["interval_seconds"]
START = datetime(2026, 12, 29, 17, 0, tzinfo=UTC)
TOPIC = "onex.evt.test.records.v1"


class Broker:
    """A fake bus: each group holds (committed, end) on one partition of one topic."""

    def __init__(self) -> None:
        self.groups: dict[str, tuple[int, int]] = {}
        self.states: dict[str, str] = {}
        self.unreadable: set[str] = set()
        #: Further partitions of a group: partition number to (committed, end).
        self.extra: dict[str, dict[int, tuple[int, int]]] = {}
        #: Groups still listed whose committed offsets were all deleted.
        self.no_offsets: set[str] = set()
        #: Watched groups whose watched topic is gone while they hold another.
        self.other_topic: set[str] = set()
        self.down = False

    def delete(self, group: str) -> None:
        del self.groups[group]
        del self.states[group]

    def set(self, group: str, committed: int, end: int, state: str = "STABLE") -> None:
        self.groups[group] = (committed, end)
        self.states[group] = state

    def list(self, _config: Mapping[str, str]) -> dict[str, str]:
        if self.down:
            raise RuntimeError("broker read failed")
        return dict(self.states)

    def offsets(
        self, _config: Mapping[str, str], groups: list[str]
    ) -> dict[str, ModelConsumerGroupSnapshot | None]:
        return {
            g: None
            if g in self.unreadable
            else ModelConsumerGroupSnapshot(
                partitions=tuple(
                    ModelPartitionOffsets(
                        topic=self.topic(g),
                        partition=number,
                        committed_offset=committed,
                        end_offset=end,
                    )
                    for number, (committed, end) in (
                        {0: self.groups[g], **self.extra.get(g, {})}.items()
                    )
                    if g not in self.no_offsets
                )
            )
            for g in groups
        }

    def topic(self, group: str) -> str:
        if group in self.other_topic:
            return TOPIC
        for watched in POLICY["watched"]:
            if watched["consumer_group"] == group:
                return str(watched["topic"])
        return TOPIC


class Delivery:
    def __init__(self, outcome: EnumDeliveryOutcome = EnumDeliveryOutcome.DELIVERED):
        self.outcome = outcome
        self.requests: list[ModelLabAlarmDeliveryRequest] = []

    def handle(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        self.requests.append(request)
        return ModelLabAlarmDeliveryResult(
            correlation_id=request.correlation_id,
            condition=request.condition,
            outcome=self.outcome,
            deliveries=(),
            cleared=(),
            retried=(),
            state_kept=True,
        )

    def alarmed(self) -> set[str]:
        return {a.subject for r in self.requests for a in r.alarms}


class Run:
    def __init__(self, tmp_path: Path, delivery: Delivery | None = None) -> None:
        self.broker = Broker()
        self.delivery = delivery or Delivery()
        self.now = START
        self.state_dir = tmp_path

    def tick(self, minutes: float) -> ModelConsumerGroupCensus:
        self.now = START + timedelta(minutes=minutes)
        handler = HandlerConsumerGroupGuardEffect(
            state_reader=lambda _config: {"STABLE": 1},
            broker_resolver=lambda _lane: ("broker", "env", {}),
            group_lister=self.broker.list,
            offset_reader=self.broker.offsets,
            clock=lambda: self.now,
        )
        census = asyncio.run(
            handler.handle(ModelConsumerGroupGuardRequest(bus_lane="dev"))
        )
        return handler.watch_progress(
            census, self.state_dir, HandlerProjectionLagAlarm(), self.delivery
        )


def test_declared_bound_holds_at_the_scheduled_cadence() -> None:
    no_progress = POLICY["no_progress"]
    assert no_progress["alarm_within_seconds"] == 600
    assert no_progress["stall_after_seconds"] + CADENCE <= 600


def test_offset_that_stands_still_with_records_waiting_fires_by_10_minutes(
    tmp_path: Path,
) -> None:
    run = Run(tmp_path)
    run.broker.set("g.one", 5, 100)
    run.broker.set("g.two", 7, 9, state="EMPTY")
    run.tick(0)
    assert run.delivery.alarmed() == set()
    census = run.tick(5)
    census = run.tick(10)
    assert run.delivery.alarmed() == {"g.one", "g.two"}
    assert census.groups_stalled == 2
    assert census.status == "OK"


def test_rewind_of_the_same_record_fires(tmp_path: Path) -> None:
    run = Run(tmp_path)
    for minute, committed in ((0, 50), (5, 49), (10, 50)):
        run.broker.set("g.rewind", committed, 13000)
        run.tick(minute)
    assert run.delivery.alarmed() == {"g.rewind"}


def test_moving_group_and_empty_topic_do_not_fire(tmp_path: Path) -> None:
    run = Run(tmp_path)
    for index, minute in enumerate((0, 5, 10, 15, 20)):
        run.broker.set("g.moving", index * 10, 1000)
        run.broker.set("g.idle", 0, 0)
        run.broker.set("g.caught-up", 40, 40)
        run.tick(minute)
    assert run.delivery.requests == []


def test_recovered_group_is_cleared(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.broker.set("g.one", 5, 100)
    for minute in (0, 5, 10):
        run.tick(minute)
    run.broker.set("g.one", 100, 100)
    run.tick(15)
    assert run.delivery.requests[-1].outcome is EnumDeliveryCondition.OK


def test_undelivered_clear_is_sent_again(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.broker.set("g.one", 5, 100)
    for minute in (0, 5):
        run.tick(minute)
    run.broker.set("g.one", 100, 100)
    run.delivery.outcome = EnumDeliveryOutcome.FAILED
    assert run.tick(10).status == "FAIL"
    sent = len(run.delivery.requests)
    run.delivery.outcome = EnumDeliveryOutcome.DELIVERED
    assert run.tick(15).status == "OK"
    assert len(run.delivery.requests) == sent + 1
    assert run.delivery.requests[-1].outcome is EnumDeliveryCondition.OK


def test_old_reading_is_not_counted_after_the_reader_was_away(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.broker.set("g.one", 5, 100)
    run.tick(0)
    run.tick(600)
    assert run.delivery.requests == []


def test_empty_per_call_group_of_the_census_is_judged_too(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.broker.set("receipt-mode-client.0123456789ab", 1, 9, state="EMPTY")
    for minute in (0, 5, 10):
        run.tick(minute)
    assert run.delivery.alarmed() == {"receipt-mode-client.0123456789ab"}


def test_listed_projection_group_keeps_its_30_minute_lag_bound(tmp_path: Path) -> None:
    watched = POLICY["watched"][0]
    group = str(watched["consumer_group"])
    subject = f"lag:{group}:{watched['topic']}"
    run = Run(tmp_path)
    for index in range(7):
        # Moving, so only the lag bound can fire.
        run.broker.set(group, index * 10, watched["lag_bound_events"] + 1000)
        run.tick(index * 5)
        assert (subject in run.delivery.alarmed()) is (index * 5 >= 30)


def test_lag_window_starts_over_after_the_reader_was_away(tmp_path: Path) -> None:
    watched = POLICY["watched"][0]
    group = str(watched["consumer_group"])
    run = Run(tmp_path)
    for index, minute in enumerate((0, 600)):
        run.broker.set(group, index * 10, watched["lag_bound_events"] + 1000)
        run.tick(minute)
    assert run.delivery.requests == []


def test_undelivered_alarm_fails_the_run(tmp_path: Path) -> None:
    run = Run(tmp_path, Delivery(EnumDeliveryOutcome.FAILED))
    run.broker.set("g.one", 5, 100)
    run.tick(0)
    run.tick(5)
    census = run.tick(10)
    assert census.status == "FAIL"
    assert "alarm undelivered" in census.detail


def test_delivery_that_raises_fails_the_run(tmp_path: Path) -> None:
    class Raising(Delivery):
        def handle(
            self, request: ModelLabAlarmDeliveryRequest
        ) -> ModelLabAlarmDeliveryResult:
            raise RuntimeError("secret-token")

    run = Run(tmp_path, Raising())
    run.broker.set("g.one", 5, 100)
    run.tick(0)
    census = run.tick(5)
    assert census.status == "FAIL"
    assert "alarm undelivered: RuntimeError" in census.detail
    assert "secret-token" not in census.detail


def test_unreadable_group_fails_the_run(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.broker.set("g.one", 5, 100)
    run.broker.unreadable.add("g.one")
    census = run.tick(0)
    assert census.status == "FAIL"
    assert "1 groups unreadable" in census.detail


# --- a recovery is said only for a group read as moving (OMN-24939) -----------------------------------------------


class Real:
    """The guard over the real delivery handler on its in-memory channel, ledger and episode state."""

    def __init__(self, tmp_path: Path) -> None:
        self.channel = InMemoryAlarmChannel()
        self.run = Run(tmp_path)
        overlay = yaml.safe_load(
            (_NODES / "node_lab_alarm_deliver_effect/overlay.example.yaml").read_text()
        )
        self.run.delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(overlay),
            channel=self.channel,
            ledger=InMemoryAlarmLedger(),
            state=InMemoryDeliveryState(),
            clock=lambda: self.run.now,
        )

    @property
    def broker(self) -> Broker:
        return self.run.broker

    def tick(self, *minutes: float) -> None:
        for minute in minutes:
            self.run.tick(minute)

    def posts(self) -> list[str]:
        return [text for _, text in self.channel.posts]

    def recoveries(self) -> list[str]:
        return [text for text in self.posts() if text.startswith("Recovered:")]


def _stalled(tmp_path: Path, *groups: str) -> Real:
    real = Real(tmp_path)
    for group in groups:
        real.broker.set(group, 5, 100)
    real.tick(0, 5)
    assert len(real.posts()) == len(groups)
    return real


def test_no_recovery_after_a_missed_run(tmp_path: Path) -> None:
    real = _stalled(tmp_path, "g.one")
    real.tick(16, 21)
    assert real.recoveries() == []
    assert len(real.posts()) == 1


def test_no_recovery_after_one_failed_broker_read(tmp_path: Path) -> None:
    real = _stalled(tmp_path, "g.one")
    real.broker.down = True
    assert real.run.tick(10).status == "FAIL"
    real.broker.down = False
    real.tick(21, 26)
    assert real.recoveries() == []


def test_unread_group_keeps_its_alarm_and_its_anchor(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.broker.set("g.one", 5, 100)
    for minute in (0, 5):
        run.tick(minute)
    run.broker.unreadable.add("g.one")
    run.tick(10)
    assert len(run.delivery.requests) == 1
    run.broker.unreadable.clear()
    run.tick(13)
    assert len(run.delivery.requests) == 2
    assert run.delivery.requests[-1].outcome is EnumDeliveryCondition.ALARM
    assert [a.subject for a in run.delivery.requests[-1].alarms] == ["g.one"]


def test_deleted_group_ends_without_a_recovery_and_is_new_when_it_returns(
    tmp_path: Path,
) -> None:
    real = _stalled(tmp_path, "g.one")
    real.broker.delete("g.one")
    real.tick(10)
    assert real.recoveries() == []
    real.broker.set("g.one", 5, 100)
    real.tick(15, 20)
    assert len(real.posts()) == 2


def test_a_deleted_group_is_not_named_as_moving(tmp_path: Path) -> None:
    real = _stalled(tmp_path, "g.gone", "g.moved")
    real.broker.delete("g.gone")
    real.broker.set("g.moved", 60, 100)
    real.tick(10)
    assert real.recoveries() == ["Recovered: consumer groups moving again: g.moved"]


def test_groups_clearing_in_one_run_are_one_notice(tmp_path: Path) -> None:
    real = _stalled(tmp_path, "g.a", "g.b", "g.c")
    for group in ("g.a", "g.b", "g.c"):
        real.broker.set(group, 100, 100)
    real.tick(10, 15)
    assert real.recoveries() == [
        "Recovered: consumer groups moving again: g.a, g.b, g.c"
    ]


def test_a_refused_recovery_notice_is_one_attempt_and_is_said_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _stalled(tmp_path, "g.a", "g.b")
    for group in ("g.a", "g.b"):
        real.broker.set(group, 100, 100)
    attempts: list[str] = []

    def refuse(*, category: str, text: str) -> ModelAlarmSendReceipt:
        attempts.append(text)
        return ModelAlarmSendReceipt(delivered=False, failure="refused")

    with monkeypatch.context() as patched:
        patched.setattr(real.channel, "send", refuse)
        assert real.run.tick(10).status == "FAIL"
    assert len(attempts) == 1
    assert real.run.tick(15).status == "OK"
    assert len(real.recoveries()) == 1


def test_a_group_that_moved_while_another_stands_is_new_when_it_stalls_again(
    tmp_path: Path,
) -> None:
    real = _stalled(tmp_path, "g.one", "g.two")
    real.broker.set("g.one", 100, 100)
    real.tick(10)
    assert real.recoveries() == []
    real.broker.set("g.one", 100, 200)
    real.tick(15, 20)
    assert len(real.posts()) == 3
    assert "g.one" in real.posts()[-1]


def test_cleared_group_is_passed_while_another_alarm_stands(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.broker.set("g.one", 5, 100)
    run.broker.set("g.two", 5, 100)
    for minute in (0, 5):
        run.tick(minute)
    run.broker.set("g.one", 60, 100)
    run.tick(10)
    last = run.delivery.requests[-1]
    assert last.outcome is EnumDeliveryCondition.ALARM
    assert last.cleared_subjects == ("g.one",)


def test_no_recovery_while_another_open_alarm_is_unread(tmp_path: Path) -> None:
    real = _stalled(tmp_path, "g.one", "g.two")
    real.broker.set("g.one", 100, 100)
    real.broker.unreadable.add("g.two")
    real.tick(10)
    assert real.recoveries() == []


def test_nothing_waiting_is_a_recovery_though_the_offset_did_not_move(
    tmp_path: Path,
) -> None:
    real = _stalled(tmp_path, "g.one")
    real.broker.set("g.one", 5, 5)
    real.tick(10)
    assert len(real.recoveries()) == 1


def test_recreated_topic_that_moves_is_not_alarmed(tmp_path: Path) -> None:
    run = Run(tmp_path)
    for minute, committed, end in ((0, 500, 600), (5, 1, 10), (10, 5, 20)):
        run.broker.set("g.one", committed, end)
        run.tick(minute)
    assert run.delivery.requests == []


def test_alarm_of_a_recreated_topic_ends_once_it_moves_there(tmp_path: Path) -> None:
    real = Real(tmp_path)
    real.broker.set("g.one", 500, 600)
    real.tick(0, 5)
    real.broker.set("g.one", 1, 10)
    real.tick(10)
    assert real.recoveries() == []
    real.broker.set("g.one", 5, 20)
    real.tick(15)
    assert len(real.recoveries()) == 1


def test_every_partition_that_stood_still_must_move(tmp_path: Path) -> None:
    real = Real(tmp_path)
    real.broker.set("g.one", 5, 100)
    real.broker.extra["g.one"] = {1: (7, 100)}
    real.tick(0, 5)
    real.broker.set("g.one", 100, 100)
    real.tick(16)
    assert real.recoveries() == []
    real.broker.extra["g.one"] = {1: (100, 100)}
    real.tick(21)
    assert len(real.recoveries()) == 1


def test_partition_that_stalls_later_is_held_too(tmp_path: Path) -> None:
    real = Real(tmp_path)
    real.broker.set("g.one", 5, 100)
    real.broker.extra["g.one"] = {1: (7, 7)}
    real.tick(0, 5)
    real.broker.extra["g.one"] = {1: (7, 100)}
    real.tick(10, 15)
    real.broker.set("g.one", 100, 100)
    real.tick(26)
    assert real.recoveries() == []


def test_partition_that_is_no_longer_listed_is_not_read_as_moved(
    tmp_path: Path,
) -> None:
    real = Real(tmp_path)
    real.broker.set("g.one", 100, 100)
    real.broker.extra["g.one"] = {1: (7, 100)}
    real.tick(0, 5)
    real.broker.extra.clear()
    real.tick(10)
    assert real.recoveries() == []


def test_undelivered_clear_is_not_said_for_a_group_unread_on_the_retry(
    tmp_path: Path,
) -> None:
    run = Run(tmp_path)
    run.broker.set("g.one", 5, 100)
    for minute in (0, 5):
        run.tick(minute)
    run.broker.set("g.one", 60, 100)
    run.delivery.outcome = EnumDeliveryOutcome.FAILED
    run.tick(10)
    run.delivery.outcome = EnumDeliveryOutcome.DELIVERED
    sent = len(run.delivery.requests)
    run.broker.unreadable.add("g.one")
    run.tick(15)
    assert len(run.delivery.requests) == sent
    run.broker.unreadable.clear()
    run.broker.set("g.one", 70, 100)
    run.tick(18)
    assert run.delivery.requests[-1].recovery_detail.endswith("g.one")


def test_partition_whose_commit_is_gone_is_not_read_as_moved(tmp_path: Path) -> None:
    real = _stalled(tmp_path, "g.one")
    real.broker.groups["g.one"] = (None, 100)
    census = real.run.tick(10)
    assert real.recoveries() == []
    assert "unreadable" not in census.detail


def _watched() -> tuple[str, str, int]:
    watched = POLICY["watched"][0]
    group = str(watched["consumer_group"])
    return group, f"lag:{group}:{watched['topic']}", int(watched["lag_bound_events"])


def _lagging(tmp_path: Path) -> Real:
    """The watched group moves but stays over its bound for the sustained window."""
    group, _, bound = _watched()
    real = Real(tmp_path)
    for index in range(7):
        real.broker.set(group, index * 10, index * 10 + bound + 1000)
        real.tick(index * 5)
    assert len(real.posts()) == 1
    return real


@pytest.mark.parametrize("how", ["unreadable", "deleted", "gap"])
def test_lag_alarm_of_a_group_not_read_within_bound_is_not_recovered(
    tmp_path: Path, how: str
) -> None:
    group, _, bound = _watched()
    real = _lagging(tmp_path)
    if how == "unreadable":
        real.broker.unreadable.add(group)
        real.tick(35, 40, 45)
    elif how == "deleted":
        real.broker.delete(group)
        real.tick(35)
    else:
        real.broker.set(group, 70, 70 + bound + 1)
        real.tick(100)
    assert real.recoveries() == []


def test_lag_alarm_held_while_unread_is_recovered_once_read(tmp_path: Path) -> None:
    group, subject, bound = _watched()
    real = _lagging(tmp_path)
    real.broker.unreadable.add(group)
    real.tick(35)
    real.broker.unreadable.clear()
    real.broker.set(group, 1000, 1000 + bound - 1)
    real.tick(40)
    assert real.recoveries() == [f"Recovered: consumer groups moving again: {subject}"]


def test_lag_back_at_its_bound_is_recovered(tmp_path: Path) -> None:
    group, subject, bound = _watched()
    real = _lagging(tmp_path)
    real.broker.set(group, 1000, 1000 + bound)
    real.tick(35)
    assert real.recoveries() == [f"Recovered: consumer groups moving again: {subject}"]


# --- a partition that is gone ends its alarm (OMN-24939) ---------------------------------------------------------


def test_a_stall_after_the_stood_partition_is_gone_is_posted(tmp_path: Path) -> None:
    real = Real(tmp_path)
    real.broker.set("g.one", 100, 100)
    real.broker.extra["g.one"] = {1: (7, 100)}
    real.tick(0, 5)
    assert len(real.posts()) == 1
    real.broker.extra.clear()
    real.tick(10)
    real.broker.set("g.one", 100, 200)
    real.tick(15, 20)
    assert len(real.posts()) == 2
    assert "g.one" in real.posts()[-1]
    assert real.recoveries() == []


def test_a_gone_partition_does_not_hold_back_another_groups_recovery(
    tmp_path: Path,
) -> None:
    real = Real(tmp_path)
    real.broker.set("g.gone", 100, 100)
    real.broker.extra["g.gone"] = {1: (7, 100)}
    real.broker.set("g.moved", 5, 100)
    real.tick(0, 5)
    real.broker.extra.clear()
    real.broker.set("g.moved", 60, 100)
    real.tick(10)
    assert real.recoveries() == ["Recovered: consumer groups moving again: g.moved"]


def test_a_group_with_every_offset_deleted_ends_without_a_recovery(
    tmp_path: Path,
) -> None:
    real = _stalled(tmp_path, "g.one")
    real.broker.no_offsets.add("g.one")
    real.tick(10)
    assert real.recoveries() == []
    real.broker.no_offsets.clear()
    real.tick(15, 20)
    assert len(real.posts()) == 2


def test_the_partition_that_still_stands_keeps_the_alarm_of_a_gone_one(
    tmp_path: Path,
) -> None:
    real = Real(tmp_path)
    real.broker.set("g.one", 5, 100)
    real.broker.extra["g.one"] = {1: (7, 100)}
    real.tick(0, 5)
    real.broker.extra.clear()
    real.tick(16)
    assert real.recoveries() == []
    real.broker.set("g.one", 100, 100)
    real.tick(21)
    assert real.recoveries() == ["Recovered: consumer groups moving again: g.one"]


def test_a_gone_partition_and_a_moved_one_are_a_recovery(tmp_path: Path) -> None:
    real = Real(tmp_path)
    real.broker.set("g.one", 5, 100)
    real.broker.extra["g.one"] = {1: (7, 100)}
    real.tick(0, 5)
    real.broker.extra.clear()
    real.broker.set("g.one", 100, 100)
    real.tick(10)
    assert real.recoveries() == ["Recovered: consumer groups moving again: g.one"]


@pytest.mark.parametrize("how", ["deleted", "no_offsets", "other_topic"])
def test_lag_alarm_of_a_gone_group_ends_and_a_later_lag_is_posted(
    tmp_path: Path, how: str
) -> None:
    group, _, bound = _watched()
    real = _lagging(tmp_path)
    if how == "deleted":
        real.broker.delete(group)
    elif how == "no_offsets":
        real.broker.no_offsets.add(group)
    else:
        real.broker.other_topic.add(group)
        real.broker.set(group, 100, 100)
    real.tick(35)
    assert real.recoveries() == []
    real.broker.no_offsets.clear()
    real.broker.other_topic.clear()
    for index in range(7):
        real.broker.set(group, index * 10, index * 10 + bound + 1000)
        real.tick(40 + index * 5)
    assert len(real.posts()) == 2


# --- the planted faults that no test caught ----------------------------------------------------------------------


def test_reread_after_a_rewind_is_not_progress(tmp_path: Path) -> None:
    run = Run(tmp_path)
    for minute, committed in ((0, 50), (2, 49), (4, 50)):
        run.broker.set("g.rewind", committed, 13000)
        run.tick(minute)
    assert run.delivery.alarmed() == {"g.rewind"}


def test_the_rule_remembers_the_highest_offset_across_its_readings() -> None:
    readings = tuple(
        ModelProjectionLagReading(
            observed_at=START + timedelta(minutes=minute),
            lag_events=10,
            committed_offset=committed,
        )
        for minute, committed in ((0, 50), (2, 49), (4, 50))
    )
    answer = HandlerProjectionLagAlarm().handle(
        ModelProjectionLagAlarmRequest(
            consumer_group="g",
            topic=TOPIC,
            readings=readings,
            checked_at=START + timedelta(minutes=4),
            lag_bound_events=0,
            stall_after_seconds=240,
        )
    )
    assert answer.fire is True


def test_a_delivery_that_skips_the_alarm_fails_the_run(tmp_path: Path) -> None:
    run = Run(tmp_path, Delivery(EnumDeliveryOutcome.SKIPPED))
    run.broker.set("g.one", 5, 100)
    run.tick(0)
    assert run.tick(5).status == "FAIL"


def test_the_entry_point_watches_every_group_and_delivers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker, delivery, clock = Broker(), Delivery(), [START]
    broker.set("g.one", 5, 100)

    class Clock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> Clock:
            del tz
            return cls.fromisoformat(clock[0].isoformat())

    monkeypatch.setattr(guard, "datetime", Clock)
    monkeypatch.setattr(guard, "resolve_broker", lambda _lane: ("b", "e", {}))
    monkeypatch.setattr(guard, "read_group_states", lambda _config: {"STABLE": 1})
    monkeypatch.setattr(guard, "list_group_states", broker.list)
    monkeypatch.setattr(guard, "read_group_offsets", broker.offsets)
    monkeypatch.setattr(entry, "HandlerLabAlarmDeliverRoute", lambda: delivery)
    monkeypatch.setattr(entry, "reap", lambda census, *_args: census)
    for minute in (0, 5):
        clock[0] = START + timedelta(minutes=minute)
        assert entry.main(["--bus-lane", "dev", "--state-dir", str(tmp_path)]) == 0
    assert delivery.alarmed() == {"g.one"}


class _Answer:
    def __init__(self, payload: object) -> None:
        self.payload = payload

    def result(self, timeout: float | None = None) -> object:
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class _Admin:
    """Stand-in admin client: an end offset read any way but latest answers zero."""

    def __init__(self, _config: object) -> None:
        pass

    def list_consumer_group_offsets(
        self, requests: list[object], request_timeout: float | None = None
    ) -> dict[str, _Answer]:
        group = requests[0].group_id
        held = {
            "g.read": [TopicPartition("t", 0, 5), TopicPartition("t", 1, -1001)],
            "g.no-end": [TopicPartition("gone", 0, 5)],
        }.get(group)
        if held is None:
            return {group: _Answer(RuntimeError("group unreadable"))}
        return {group: _Answer(SimpleNamespace(topic_partitions=held))}

    def list_offsets(
        self, request: Mapping[object, object], request_timeout: float | None = None
    ) -> dict[object, _Answer]:
        return {
            tp: _Answer(
                RuntimeError("no end")
                if tp.topic == "gone"
                else SimpleNamespace(
                    offset=100 if type(spec) is type(OffsetSpec.latest()) else 0
                )
            )
            for tp, spec in request.items()
        }


def test_the_broker_reader_reads_committed_and_latest_end_offsets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("confluent_kafka.admin.AdminClient", _Admin)
    read = guard.read_group_offsets({}, ["g.read", "g.no-end", "g.refused"])
    assert read["g.no-end"] is None
    assert read["g.refused"] is None
    found = read["g.read"]
    assert found is not None
    assert [
        (p.topic, p.partition, p.committed_offset, p.end_offset)
        for p in found.partitions
    ] == [("t", 0, 5, 100)]


def test_a_partition_offset_read_in_error_leaves_the_group_unread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Erroring(_Admin):
        def list_consumer_group_offsets(
            self, requests: list[object], request_timeout: float | None = None
        ) -> dict[str, _Answer]:
            failed = SimpleNamespace(
                topic="t", partition=1, offset=-1001, error="not available"
            )
            found = [TopicPartition("t", 0, 5), failed]
            return {
                requests[0].group_id: _Answer(SimpleNamespace(topic_partitions=found))
            }

    monkeypatch.setattr("confluent_kafka.admin.AdminClient", Erroring)
    assert guard.read_group_offsets({}, ["g.read"]) == {"g.read": None}


def test_no_progress_alarm_source_declares_its_severity() -> None:
    source = load_alarm_severity_table().source(guard._CONDITION)
    assert source.severity is EnumAlarmSeverity.PAGE
    assert source.posts_via == "deliver-effect"
