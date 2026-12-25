# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A delivery that reads ``channel=failed`` says why in the job's log (OMN-24400).

A scheduled alarm job whose environment holds no Slack credential, and whose home holds no store identity, fails
every post. The delivery line carries only the step states, so the reason has to reach the log from the router.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    EnumDeliveryStep,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.handlers.alarm_route import (
    GatedAlarmChannel,
    HandlerAlarmSeverityRoute,
    load_alarm_severity_table,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.runtime_adapters import (
    ChannelFromSlackApi,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect/overlay.example.yaml"
)
_CONDITION = "dev_tag_heartbeat"
_CLOCK = datetime(2026, 11, 12, 4, 0, tzinfo=UTC)


def _no_http(*_args: object) -> tuple[int, bytes]:
    raise AssertionError("no post may be attempted without a credential")


def test_error_chain_a_missing_channel_credential_is_named_in_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    channel = ChannelFromSlackApi(5, environ={"HOME": str(tmp_path)}, http=_no_http)
    gate = GatedAlarmChannel(channel)
    route = HandlerAlarmSeverityRoute(
        table=load_alarm_severity_table(),
        gate=gate,
        channel=channel,
        inner=HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(_EXAMPLE.read_text(encoding="utf-8"))
            ),
            channel=gate,
            ledger=InMemoryAlarmLedger(),
            state=InMemoryDeliveryState(),
            clock=lambda: _CLOCK,
        ),
        digest=InMemoryDeliveryState(),
        clock=lambda: _CLOCK,
    )

    with caplog.at_level(logging.WARNING):
        result = route.handle(
            ModelLabAlarmDeliveryRequest(
                correlation_id="channel-failed-1",
                condition=_CONDITION,
                outcome=EnumDeliveryCondition.ALARM,
                alarms=(
                    ModelLabAlarm(
                        condition=_CONDITION, subject="example", detail="behind"
                    ),
                ),
                evidence="example",
            )
        )

    assert result.outcome is EnumDeliveryOutcome.FAILED
    assert [d.channel for d in result.deliveries] == [EnumDeliveryStep.FAILED]
    assert "SLACK_BOT_TOKEN and SLACK_CHANNEL_ID is not resolvable" in caplog.text
    assert _CONDITION in caplog.text
