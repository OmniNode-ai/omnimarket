# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Walk the capture-arrival-compare -> lab-alarm-delivery chain (OMN-28246)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.handlers.handler_capture_arrival_compare import (
    HandlerCaptureArrivalCompare,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.models import (
    EnumArrivalStatus,
    ModelArrivedCount,
    ModelCaptureArrivalCompareRequest,
    ModelCaptureArrivalSettings,
    ModelHostTranscriptCount,
    ModelSourceCount,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[1] / "src/omnimarket/nodes"


def _contract(node: str) -> dict[str, Any]:
    raw = yaml.safe_load((NODES / node / "contract.yaml").read_text())
    assert isinstance(raw, dict)
    return raw


def test_contract_topics_wire_arrival_compare_to_alarm_delivery() -> None:
    arrival = _contract("node_capture_arrival_compare_effect")
    delivery = _contract("node_lab_alarm_deliver_effect")

    command = arrival["runtime_dispatch"]["command_topic"]
    alarm = arrival["alarm_command_topic"]

    assert command in arrival["event_bus"]["subscribe_topics"]
    assert (
        arrival["terminal_event"] == "onex.evt.omnimarket.capture-arrival-compared.v1"
    )
    assert arrival["terminal_event"] in arrival["event_bus"]["publish_topics"]
    assert alarm in arrival["event_bus"]["publish_topics"]
    assert alarm in delivery["event_bus"]["subscribe_topics"]


def test_247_of_1419_chain_triggers_alarm_delivery() -> None:
    arrival = _contract("node_capture_arrival_compare_effect")
    alarm_command_topic = arrival["alarm_command_topic"]

    sent: list[tuple[str, bytes]] = []

    settings = ModelCaptureArrivalSettings(
        allowed_gap=10, expected_hosts=("lab-workers",)
    )

    end = datetime(2026, 12, 23, 23, 40, tzinfo=UTC)
    start = end - timedelta(hours=1)

    published = (
        ModelHostTranscriptCount(
            host="lab-workers",
            window_start=start,
            window_end=start + timedelta(hours=1),
            sources=(ModelSourceCount(source="claude", tool_calls=1419, prompts=3),),
        ),
    )
    arrived = (
        ModelArrivedCount(
            host="lab-workers", source="claude", tool_calls=247, prompts=3
        ),
    )

    class FakeReader:
        def read(self, s: datetime, e: datetime) -> Any:
            return arrived

    request = ModelCaptureArrivalCompareRequest(
        correlation_id=uuid4(), window_end=end, published=published
    )

    handler = HandlerCaptureArrivalCompare(
        event_publisher=lambda t, p: sent.append((t, p)),
        reader_factory=lambda: FakeReader(),
        settings_loader=lambda: settings,
    )
    result = handler.handle(request)

    (row,) = result.rows
    assert row.gap_tool_calls == 1172
    assert result.status is EnumArrivalStatus.GAP

    assert len(sent) >= 1
    assert sent[0][0] == alarm_command_topic
    alarm_request = ModelLabAlarmDeliveryRequest.model_validate_json(sent[0][1])
    assert alarm_request.outcome is EnumDeliveryCondition.ALARM
