# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An open dev_tag_heartbeat alarm gets one MSG row to a declared owner, with no scheduled roll (OMN-27589).

The delivery alone runs here: no rollout node, no owner route and no repeat interval in the overlay.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryStep,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.owner_adapters import (
    delivery_alarm_owners,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)
_CONDITION = "dev_tag_heartbeat"
_START = datetime(2026, 12, 27, 6, 0, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.now = _START

    def __call__(self) -> datetime:
        return self.now


class _Rig:
    def __init__(self, **overrides: object) -> None:
        document = yaml.safe_load(
            (_NODE / "overlay.example.yaml").read_text(encoding="utf-8")
        )
        document.pop("repeat_interval_minutes", None)
        document.update(overrides)
        self.clock = _Clock()
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        self.handler = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(document),
            channel=self.channel,
            ledger=self.ledger,
            state=InMemoryDeliveryState(),
            clock=self.clock,
            owners=delivery_alarm_owners(),
        )

    def run(
        self,
        after: timedelta,
        outcome: EnumDeliveryCondition = EnumDeliveryCondition.ALARM,
    ) -> list[EnumDeliveryStep]:
        self.clock.now = _START + after
        alarms = (
            (
                ModelLabAlarm(
                    condition=_CONDITION,
                    subject="dev-tag-heartbeat:repo-a",
                    detail="behind 27564 s, bound 1800 s",
                ),
            )
            if outcome is EnumDeliveryCondition.ALARM
            else ()
        )
        result = self.handler.handle(
            ModelLabAlarmDeliveryRequest(
                correlation_id="c-1",
                condition=_CONDITION,
                outcome=outcome,
                alarms=alarms,
                evidence="heartbeat read",
            )
        )
        return [delivery.owner for delivery in result.deliveries]

    def owner_rows(self) -> list[list[str]]:
        return [row.split(" | ") for _, row in self.ledger.rows if " | MSG | " in row]


def test_alarm_open_two_hours_yields_exactly_one_owner_row() -> None:
    rig = _Rig()
    rig.run(timedelta(0))
    assert rig.owner_rows() == []

    assert rig.run(timedelta(hours=2)) == [EnumDeliveryStep.DELIVERED]
    [cells] = rig.owner_rows()
    assert "to=operator" in cells
    assert "still open after 2h" in cells[-1]
    assert "behind 27564 s" in cells[-1]

    rig.run(timedelta(hours=2, minutes=5))
    assert len(rig.owner_rows()) == 1


def test_owner_row_waits_for_the_declared_bound() -> None:
    rig = _Rig()
    rig.run(timedelta(0))
    rig.run(timedelta(minutes=59))
    assert rig.owner_rows() == []


def test_owner_row_repeats_only_past_the_redispatch_bound() -> None:
    rig = _Rig()
    rig.run(timedelta(0))
    rig.run(timedelta(hours=2))
    rig.run(timedelta(hours=25))
    assert len(rig.owner_rows()) == 1
    rig.run(timedelta(hours=26))
    assert len(rig.owner_rows()) == 2


def test_recovery_ends_the_episode_and_its_owner_clock() -> None:
    rig = _Rig()
    rig.run(timedelta(0))
    rig.run(timedelta(hours=2))
    rig.run(timedelta(hours=3), EnumDeliveryCondition.OK)
    rig.run(timedelta(hours=4))
    assert len(rig.owner_rows()) == 1
    rig.run(timedelta(hours=5))
    assert len(rig.owner_rows()) == 2


def test_indeterminate_read_does_not_restart_the_owner_clock() -> None:
    rig = _Rig()
    rig.run(timedelta(0))
    rig.run(timedelta(minutes=30), EnumDeliveryCondition.INDETERMINATE)
    rig.run(timedelta(hours=1))
    assert len(rig.owner_rows()) == 1


def test_settings_override_names_the_owner_lane() -> None:
    rig = _Rig(declared_owner_lane="lane-from-the-store")
    rig.run(timedelta(0))
    rig.run(timedelta(hours=2))
    [cells] = rig.owner_rows()
    assert "to=lane-from-the-store" in cells


def test_an_owner_route_for_the_condition_replaces_the_declared_owner() -> None:
    route = {
        "lane": "routed-lane",
        "ticket": "OMN-27589",
        "push_category": "owner-push",
        "push_template": "{condition} {subject} {detail} {evidence}",
        "text_template": "{condition} {subject} {detail} {evidence}",
    }
    rig = _Rig(owner_routes={_CONDITION: route})
    rig.run(timedelta(0))
    rig.run(timedelta(hours=2))
    [cells] = rig.owner_rows()
    assert "to=routed-lane" in cells
