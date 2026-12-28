# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An alarm whose channel has no destination fails loudly and falls back to the declared fallback route (OMN-28167)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    EnumDeliveryStep,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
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

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)
_CONDITION = "host_down"
_KEY = f"{_CONDITION}:lab-host-a"
_NO_DESTINATION = "no channel is resolved on this host"
_START = datetime(2026, 11, 12, 6, 0, tzinfo=UTC)


_ROUTE = {
    "lane": "example-fallback-lane",
    "ticket": "OMN-4",
    "text_template": "lab alarm {condition} on {subject} did NOT reach its channel ({failure}): {detail}",
}


def _raw() -> dict[str, object]:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def _overlay(*, fallback: bool = True) -> ModelDeliveryOverlay:
    raw = _raw()
    if fallback:
        raw["fallback_route"] = dict(_ROUTE)
    return ModelDeliveryOverlay.model_validate(raw)


class _Rig:
    def __init__(self, *, fallback: bool = True) -> None:
        self.channel = InMemoryAlarmChannel()
        self.channel.refuse = _NO_DESTINATION
        self.ledger = InMemoryAlarmLedger()
        self.state = InMemoryDeliveryState()
        self.now = _START
        self.handler = HandlerLabAlarmDeliver(
            overlay=_overlay(fallback=fallback),
            channel=self.channel,
            ledger=self.ledger,
            state=self.state,
            clock=lambda: self.now,
        )

    def raise_alarm(self) -> ModelLabAlarmDeliveryResult:
        return self.handler.handle(
            ModelLabAlarmDeliveryRequest(
                correlation_id="c-1",
                condition=_CONDITION,
                outcome=EnumDeliveryCondition.ALARM,
                alarms=(
                    ModelLabAlarm(
                        condition=_CONDITION,
                        subject="lab-host-a",
                        detail="does not answer | for 300s",
                    ),
                ),
                evidence="1 of 3 hosts silent",
            )
        )

    def msg_rows(self) -> list[str]:
        return [row for _, row in self.ledger.rows if " | MSG | " in row]


def test_a_refused_channel_appends_one_fallback_row_and_the_run_still_fails() -> None:
    rig = _Rig()
    route = _overlay().fallback_route
    assert route is not None
    result = rig.raise_alarm()
    assert result.outcome is EnumDeliveryOutcome.FAILED
    assert _NO_DESTINATION in result.failure
    [delivery] = result.deliveries
    assert delivery.channel is EnumDeliveryStep.FAILED
    assert delivery.fallback is EnumDeliveryStep.DELIVERED
    assert delivery.fallback_request_id
    [row] = rig.msg_rows()
    cells = row.split(" | ")
    assert f"to={route.lane}" in cells
    assert f"ticket={route.ticket}" in cells
    assert "lab-host-a" in row
    assert _NO_DESTINATION in row
    assert "does not answer / for 300s" in row, "the detail cannot forge a cell"


def test_the_next_tick_retries_the_channel_and_appends_no_second_fallback_row() -> None:
    rig = _Rig()
    rig.raise_alarm()
    rig.now += timedelta(minutes=10)
    again = rig.raise_alarm()
    assert again.outcome is EnumDeliveryOutcome.FAILED
    assert again.deliveries[0].fallback is EnumDeliveryStep.SUPPRESSED
    assert len(rig.msg_rows()) == 1
    rig.channel.refuse = None
    rig.now += timedelta(minutes=10)
    landed = rig.raise_alarm()
    assert landed.deliveries[0].channel is EnumDeliveryStep.DELIVERED
    assert len(rig.channel.posts) == 1
    assert len(rig.msg_rows()) == 1


def test_a_refused_ledger_keeps_the_fallback_row_until_it_lands() -> None:
    rig = _Rig()
    rig.ledger.refuse = "the ledger writer is off"
    both = rig.raise_alarm()
    assert both.outcome is EnumDeliveryOutcome.FAILED
    assert both.deliveries[0].fallback is EnumDeliveryStep.FAILED
    assert _NO_DESTINATION in both.failure
    assert "the ledger writer is off" in both.failure
    rig.ledger.refuse = None
    rig.channel.refuse = None
    rig.now += timedelta(minutes=10)
    recovered = rig.raise_alarm()
    [row] = rig.msg_rows()
    assert _NO_DESTINATION in row, "the kept row names why the channel failed"
    assert recovered.deliveries[0].fallback is EnumDeliveryStep.DELIVERED


def test_a_delivered_post_appends_no_fallback_row() -> None:
    rig = _Rig()
    rig.channel.refuse = None
    result = rig.raise_alarm()
    assert result.outcome is EnumDeliveryOutcome.DELIVERED
    assert result.deliveries[0].fallback is EnumDeliveryStep.NOT_DUE
    assert rig.msg_rows() == []


def test_without_a_fallback_route_the_failure_says_there_is_none() -> None:
    rig = _Rig(fallback=False)
    result = rig.raise_alarm()
    assert result.outcome is EnumDeliveryOutcome.FAILED
    assert "no fallback_route is declared" in result.failure
    assert rig.msg_rows() == []


def test_a_fallback_template_without_its_placeholders_is_refused() -> None:
    raw = _raw()
    raw["fallback_route"] = {
        **_ROUTE,
        "text_template": "alarm {condition} on {subject}: {detail}",
    }
    with pytest.raises(ValueError, match="failure"):
        ModelDeliveryOverlay.model_validate(raw)
