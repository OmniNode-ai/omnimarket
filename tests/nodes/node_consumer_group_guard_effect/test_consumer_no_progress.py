# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A consumer group that stands still with records waiting raises an alarm within 10 minutes (OMN-24939)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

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
from omnimarket.nodes.node_automation_run_observer_effect.sources.source_consumer_group import (
    ModelConsumerGroupSnapshot,
    ModelPartitionOffsets,
)
from omnimarket.nodes.node_consumer_group_guard_effect.handlers.handler_consumer_group_guard import (
    HandlerConsumerGroupGuardEffect,
)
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

    def set(self, group: str, committed: int, end: int, state: str = "STABLE") -> None:
        self.groups[group] = (committed, end)
        self.states[group] = state

    def list(self, _config: Mapping[str, str]) -> dict[str, str]:
        return dict(self.states)

    def offsets(
        self, _config: Mapping[str, str], groups: list[str]
    ) -> dict[str, ModelConsumerGroupSnapshot | None]:
        return {
            g: None
            if g in self.unreadable
            else ModelConsumerGroupSnapshot(
                partitions=(
                    ModelPartitionOffsets(
                        topic=self.topic(g),
                        partition=0,
                        committed_offset=self.groups[g][0],
                        end_offset=self.groups[g][1],
                    ),
                )
            )
            for g in groups
        }

    def topic(self, group: str) -> str:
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
    run.delivery.outcome = EnumDeliveryOutcome.DELIVERED
    assert run.tick(15).status == "OK"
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
