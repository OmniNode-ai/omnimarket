# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A new Temporal alarm episode reaches the alert channel once, through the lab alarm delivery, and so does its recovery.

The channel and the bus are stubs: nothing is posted to a real channel.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.contract_topics import lab_alarm_delivery_requested_topic
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_health_alarm import (
    HandlerTemporalHealthAlarm,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_health_alarm import (
    ModelScheduleRuns,
    ModelTemporalHealthAlarmRequest,
    ModelTemporalHealthAlarmResult,
    ModelTemporalHealthFacts,
    ModelTemporalHealthSettings,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.runtime_temporal_health_alarm import (
    bus_notifier,
    load_settings,
)

NOW = datetime(2026, 12, 26, 11, 0, 0, tzinfo=UTC)
SETTINGS = ModelTemporalHealthSettings(row_ticket="OMN-24900")
DELIVER_NODE = (
    Path(__file__).parents[3] / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)


class Sender:
    def __init__(self) -> None:
        self.sent: list[ModelLabAlarmDeliveryRequest] = []
        self.error = ""

    def __call__(self, request: ModelLabAlarmDeliveryRequest) -> str:
        if self.error:
            return self.error
        self.sent.append(request)
        return ""


def _tick(
    handler: HandlerTemporalHealthAlarm,
    state: Path,
    minute: int,
    *,
    down: bool = False,
    runs: tuple[str, ...] | None = None,
) -> ModelTemporalHealthAlarmResult:
    at = NOW + timedelta(minutes=minute)
    facts = ModelTemporalHealthFacts(
        read_at=at,
        server_answers=not down,
        worker_polling=not down,
        newest_poll_at=None if down else at,
        schedule_runs=()
        if runs is None
        else (ModelScheduleRuns(schedule_id="floor", statuses=runs),),
    )
    return handler.handle(
        ModelTemporalHealthAlarmRequest(facts=facts, host="lab-a", state_dir=state)
    )


def _handler(sender: Sender, row_error: str = "") -> HandlerTemporalHealthAlarm:
    return HandlerTemporalHealthAlarm(
        settings=SETTINGS, append=lambda _row: row_error, notify=sender
    )


def test_new_episode_is_sent_once_and_recovery_once(tmp_path: Path) -> None:
    sender = Sender()
    handler = _handler(sender)
    for minute in range(3):
        _tick(handler, tmp_path, minute, down=True)
    _tick(handler, tmp_path, 3)
    _tick(handler, tmp_path, 4)

    assert [r.outcome for r in sender.sent] == [
        EnumDeliveryCondition.ALARM,
        EnumDeliveryCondition.OK,
    ]
    alarm, recovery = sender.sent
    assert alarm.condition == recovery.condition
    assert "server-down" in alarm.alarms[0].detail
    assert recovery.recovery_detail


def test_the_delivery_posts_the_alarm_and_the_recovery_once_each(
    tmp_path: Path,
) -> None:
    """The requests go through the existing delivery, over a stub channel."""
    overlay = ModelDeliveryOverlay.model_validate(
        yaml.safe_load(
            (DELIVER_NODE / "overlay.example.yaml").read_text(encoding="utf-8")
        )
    )
    channel = InMemoryAlarmChannel()
    delivery = HandlerLabAlarmDeliver(
        overlay=overlay,
        channel=channel,
        ledger=InMemoryAlarmLedger(),
        state=InMemoryDeliveryState(),
        clock=lambda: NOW,
    )

    def notify(request: ModelLabAlarmDeliveryRequest) -> str:
        delivery.handle(request)
        return ""

    handler = HandlerTemporalHealthAlarm(
        settings=SETTINGS, append=lambda _row: "", notify=notify
    )
    for minute in range(3):
        _tick(handler, tmp_path, minute, down=True)
    assert len(channel.posts) == 1
    for minute in range(3, 6):
        _tick(handler, tmp_path, minute)

    assert len(channel.posts) == 2
    assert channel.posts[1][1].startswith("Recovered: ")


def test_a_send_that_fails_is_tried_again_and_never_raises(tmp_path: Path) -> None:
    sender = Sender()
    sender.error = "broker refused"
    handler = _handler(sender)
    result = _tick(handler, tmp_path, 0, down=True)
    assert result.notices[0].error == "broker refused"

    sender.error = ""
    _tick(handler, tmp_path, 1, down=True)
    _tick(handler, tmp_path, 2, down=True)
    assert len(sender.sent) == 1

    sender.error = "broker refused"
    _tick(handler, tmp_path, 3)
    sender.error = ""
    _tick(handler, tmp_path, 4)
    _tick(handler, tmp_path, 5)
    assert [r.outcome for r in sender.sent] == [
        EnumDeliveryCondition.ALARM,
        EnumDeliveryCondition.OK,
    ]


def test_the_send_does_not_wait_for_the_ledger_row(tmp_path: Path) -> None:
    sender = Sender()
    handler = _handler(sender, row_error="ledger host unreachable")
    _tick(handler, tmp_path, 0, down=True)
    _tick(handler, tmp_path, 1, down=True)
    assert len(sender.sent) == 1


def test_a_schedule_episode_has_its_own_notices(tmp_path: Path) -> None:
    sender = Sender()
    handler = _handler(sender)
    _tick(handler, tmp_path, 0, runs=("failed", "failed"))
    _tick(handler, tmp_path, 1, runs=("failed", "failed"))
    _tick(handler, tmp_path, 2)  # the runs were not read: nothing has recovered
    _tick(handler, tmp_path, 3, down=True)
    _tick(handler, tmp_path, 4, runs=("completed", "failed"))

    seen = [(r.condition, r.outcome) for r in sender.sent]
    schedule = seen[0][0]
    server = seen[1][0]
    assert schedule != server
    assert "floor" in schedule
    assert seen == [
        (schedule, EnumDeliveryCondition.ALARM),
        (server, EnumDeliveryCondition.ALARM),
        (server, EnumDeliveryCondition.OK),
        (schedule, EnumDeliveryCondition.OK),
    ]


def test_bus_notifier_publishes_a_command_the_delivery_reads() -> None:
    published: list[tuple[str, bytes]] = []

    class Bus:
        async def publish(self, topic: str, key: bytes, value: bytes) -> None:
            published.append((topic, value))

    lanes: list[object] = []

    @contextlib.asynccontextmanager
    async def opener(**kwargs: object) -> AsyncIterator[Bus]:
        lanes.append(kwargs["lane"])
        yield Bus()

    settings = load_settings({})
    notify = bus_notifier(settings, registry_root=None, opener=opener)
    assert notify is not None

    request = ModelLabAlarmDeliveryRequest(
        correlation_id="c1",
        condition="temporal_down/lab-a",
        outcome=EnumDeliveryCondition.OK,
        recovery_detail="healthy again",
    )
    assert notify(request) == ""
    [(topic, value)] = published
    assert topic == lab_alarm_delivery_requested_topic()
    envelope = ModelEventEnvelope[dict[str, object]].model_validate_json(value)
    assert ModelLabAlarmDeliveryRequest.model_validate(envelope.payload) == request
    assert lanes == [settings.notice_bus_lane]


def test_bus_notifier_reports_a_bus_that_cannot_be_opened() -> None:
    @contextlib.asynccontextmanager
    async def opener(**kwargs: object) -> AsyncIterator[None]:
        raise OSError("no broker")
        yield None

    notify = bus_notifier(load_settings({}), registry_root=None, opener=opener)
    assert notify is not None
    error = notify(
        ModelLabAlarmDeliveryRequest(
            correlation_id="c2",
            condition="temporal_down/lab-a",
            outcome=EnumDeliveryCondition.OK,
        )
    )
    assert "no broker" in error


def test_no_notice_lane_means_no_notifier() -> None:
    assert bus_notifier(ModelTemporalHealthSettings(), registry_root=None) is None
