# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A post the alert-channel library delivered is not a failed delivery (OMN-26511).

The recorded lab output: every DELIVERY line read ``channel=failed ledger=delivered`` (or ``suppressed``) and the
digest's err log read ``alert_channel_alarm returned 0 but printed no Slack message timestamp``. The library's own
contract is "returns 0 delivered / 1 not delivered" and it prints nothing on success, but the sender demanded a
timestamp on stdout, so every delivered post was recorded as a failure. Golden: a library that returns 0 and
prints nothing is a delivery, through the sender, the runtime channel adapter and the delivery handler. Failing
controls: exit 1 and exit 2 stay failures, and a library that prints a timestamp still reports it.
"""

from __future__ import annotations

import stat
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    EnumDeliveryStep,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_automation_liveness_watchdog_effect.handlers.alert_channel_sender import (
    EXIT_ZERO_REF,
    AlertChannelAlarmSender,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.runtime_adapters import (
    ChannelFromLibrary,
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
_RECORDED_FAILURE = (
    "alert_channel_alarm returned 0 but printed no Slack message timestamp"
)
_SILENT_SUCCESS = "alert_channel_alarm() { return 0; }\n"


def _library(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "alert-channel.sh"
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _handler(
    library: Path,
) -> tuple[HandlerLabAlarmDeliver, InMemoryAlarmLedger]:
    overlay = ModelDeliveryOverlay.model_validate(
        yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    )
    ledger = InMemoryAlarmLedger()
    handler = HandlerLabAlarmDeliver(
        overlay=overlay,
        channel=ChannelFromLibrary(library, 10),
        ledger=ledger,
        state=InMemoryDeliveryState(),
        clock=lambda: datetime(2026, 12, 1, 15, 0, tzinfo=UTC),
    )
    return handler, ledger


def _request() -> ModelLabAlarmDeliveryRequest:
    return ModelLabAlarmDeliveryRequest(
        correlation_id="c-1",
        condition="dev_tag_heartbeat",
        outcome=EnumDeliveryCondition.ALARM,
        alarms=(
            ModelLabAlarm(
                condition="dev_tag_heartbeat",
                subject="dev-tag-heartbeat:omnimarket",
                detail="the dev tag has not moved",
            ),
        ),
        evidence="one repo read",
        write=True,
    )


def test_silent_success_golden_sender_reports_delivered(tmp_path: Path) -> None:
    receipt = AlertChannelAlarmSender(_library(tmp_path, _SILENT_SUCCESS)).send(
        episode_id=uuid4(), category="lab-alarm", text="boom"
    )
    assert receipt.delivered is True
    assert receipt.failure is None
    assert receipt.message_ref == EXIT_ZERO_REF


def test_silent_success_golden_delivery_line_reads_channel_delivered(
    tmp_path: Path,
) -> None:
    handler, ledger = _handler(_library(tmp_path, _SILENT_SUCCESS))
    result = handler.handle(_request())
    [delivery] = result.deliveries
    assert delivery.key == "dev_tag_heartbeat:dev-tag-heartbeat:omnimarket"
    assert delivery.channel is EnumDeliveryStep.DELIVERED
    assert delivery.ledger is EnumDeliveryStep.DELIVERED
    assert result.outcome is EnumDeliveryOutcome.DELIVERED
    assert len(ledger.rows) == 1
    assert _RECORDED_FAILURE not in result.failure


def test_silent_success_failing_control_nonzero_exits_stay_failures(
    tmp_path: Path,
) -> None:
    for code in (1, 2):
        library = _library(tmp_path, f"alert_channel_alarm() {{ return {code}; }}\n")
        receipt = AlertChannelAlarmSender(library).send(
            episode_id=uuid4(), category="lab-alarm", text="boom"
        )
        assert receipt.delivered is False
        assert receipt.failure is not None
        assert f"returned {code}" in receipt.failure


def test_silent_success_failing_control_refused_channel_reads_failed(
    tmp_path: Path,
) -> None:
    handler, _ = _handler(_library(tmp_path, "alert_channel_alarm() { return 1; }\n"))
    result = handler.handle(_request())
    [delivery] = result.deliveries
    assert delivery.channel is EnumDeliveryStep.FAILED
    assert "returned 1" in result.failure


def test_silent_success_a_printed_timestamp_is_still_the_receipt(
    tmp_path: Path,
) -> None:
    library = _library(
        tmp_path, "alert_channel_alarm() { echo '1760000000.000100'; return 0; }\n"
    )
    receipt = AlertChannelAlarmSender(library).send(
        episode_id=uuid4(), category="lab-alarm", text="boom"
    )
    assert receipt.delivered is True
    assert receipt.message_ref == "1760000000.000100"


def test_silent_success_failing_control_timeout_stays_a_failure(
    tmp_path: Path,
) -> None:
    library = _library(tmp_path, "alert_channel_alarm() { sleep 5; return 0; }\n")
    receipt = AlertChannelAlarmSender(library, timeout_seconds=0.5).send(
        episode_id=uuid4(), category="lab-alarm", text="boom"
    )
    assert receipt.delivered is False
    assert receipt.failure is not None
    assert "timed out" in receipt.failure


def test_silent_success_failing_control_missing_library_stays_a_failure(
    tmp_path: Path,
) -> None:
    receipt = AlertChannelAlarmSender(tmp_path / "absent.sh").send(
        episode_id=uuid4(), category="lab-alarm", text="boom"
    )
    assert receipt.delivered is False
    assert receipt.failure is not None
    assert "not found" in receipt.failure
