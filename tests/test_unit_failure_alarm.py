# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed lab user unit raises one alarm per host and unit through the delivery node (OMN-28112)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect import (
    runtime_unit_failure_alarm as command,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    ModelDeliveryOverlay,
)

pytestmark = pytest.mark.unit

_NODE = Path(command.__file__).resolve().parent
_TOPIC = "onex.cmd.omnimarket.lab-alarm-delivery-requested.v1"


class _Sent:
    """Records what the command publishes; no broker."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str, bytes]] = []

    async def __call__(
        self, *, topic: str, key: str, value: bytes, lane: str, root: Path
    ) -> None:
        self.messages.append((topic, key, value))

    def requests(self) -> list[ModelLabAlarmDeliveryRequest]:
        return [
            ModelLabAlarmDeliveryRequest.model_validate(
                yaml.safe_load(value)["payload"]
            )
            for _, _, value in self.messages
        ]


def _run(
    sent: _Sent, unit: str, *, result: str = "exit-code", status: str = "1"
) -> int:
    return command.main(
        [
            "--unit",
            unit,
            "--host",
            "example-host",
            "--result",
            result,
            "--exit-code",
            "exited",
            "--exit-status",
            status,
            "--bus-lane",
            "dev",
            "--workspace-root",
            "/example/registry",
        ],
        send=sent,
    )


def _delivery() -> tuple[
    HandlerLabAlarmDeliver, InMemoryAlarmChannel, InMemoryAlarmLedger
]:
    overlay: Mapping[str, Any] = yaml.safe_load(
        (_NODE / "overlay.example.yaml").read_text(encoding="utf-8")
    )
    channel, ledger = InMemoryAlarmChannel(), InMemoryAlarmLedger()
    handler = HandlerLabAlarmDeliver(
        overlay=ModelDeliveryOverlay.model_validate(overlay),
        channel=channel,
        ledger=ledger,
        state=InMemoryDeliveryState(),
        clock=lambda: datetime(2026, 1, 1, tzinfo=UTC),
    )
    return handler, channel, ledger


def test_failed_unit_publishes_one_request_for_host_and_unit() -> None:
    sent = _Sent()
    assert _run(sent, "onex-example.service") == 0
    (request,) = sent.requests()
    assert sent.messages[0][0] == _TOPIC
    assert request.condition == "lab_unit_failed"
    assert request.outcome is EnumDeliveryCondition.ALARM
    assert [a.subject for a in request.alarms] == ["example-host/onex-example.service"]
    assert "failed" in request.alarms[0].detail


@pytest.mark.parametrize(
    ("unit", "status"),
    [("onex-ledger-file-census.service", "1"), ("onex-disk-watermark.service", "2")],
)
def test_a_declared_finding_exit_is_named_as_a_finding(unit: str, status: str) -> None:
    sent = _Sent()
    assert _run(sent, unit, status=status) == 0
    (request,) = sent.requests()
    assert request.condition == "lab_unit_finding"
    assert "finding" in request.alarms[0].detail


def test_another_exit_of_a_finding_unit_is_a_failed_run() -> None:
    sent = _Sent()
    _run(sent, "onex-disk-watermark.service", status="3")
    _run(sent, "onex-disk-watermark.service", result="timeout", status="2")
    assert [r.condition for r in sent.requests()] == ["lab_unit_failed"] * 2


def test_a_repeated_failure_raises_one_alarm_per_host_and_unit() -> None:
    sent = _Sent()
    for unit in ("onex-a.service", "onex-a.service", "onex-b.service"):
        _run(sent, unit)
    handler, channel, ledger = _delivery()
    for request in sent.requests():
        handler.handle(request)
    assert len(channel.posts) == 2
    assert len(ledger.rows) == 2


def test_success_sends_a_recovery_notice_and_ends_only_that_unit() -> None:
    sent = _Sent()
    _run(sent, "onex-a.service")
    _run(sent, "onex-b.service")
    handler, channel, _ = _delivery()
    for request in sent.requests():
        handler.handle(request)
    recovered = _Sent()
    assert _run(recovered, "onex-a.service", result="success", status="0") == 0
    results = [handler.handle(request) for request in recovered.requests()]
    assert [key for r in results for key in r.cleared] == [
        "lab_unit_failed:example-host/onex-a.service"
    ]
    assert len(channel.posts) == 3
    assert "Recovered" in channel.posts[-1][1]
    again = _Sent()
    _run(again, "onex-a.service")
    _run(again, "onex-b.service")
    for request in again.requests():
        handler.handle(request)
    assert len(channel.posts) == 4


def test_a_publish_that_fails_exits_nonzero(capsys: pytest.CaptureFixture[str]) -> None:
    async def refuse(**_: object) -> None:
        raise OSError("broker refused")

    code = command.main(
        [
            "--unit",
            "onex-a.service",
            "--host",
            "example-host",
            "--result",
            "exit-code",
            "--bus-lane",
            "dev",
            "--workspace-root",
            "/example/registry",
        ],
        send=refuse,
    )
    assert code == command.EXIT_NOT_PUBLISHED
    assert "broker refused" in capsys.readouterr().err


def test_the_contract_grants_the_host_login_and_names_the_caller() -> None:
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
    granted = {
        (grant["principal"], row["name"], row["operation"])
        for grant in contract["broker_acl_grants"]
        for row in grant["grants"]
    }
    for operation in ("WRITE", "DESCRIBE"):
        assert ("${ONEX_ACL_HOST_RECONCILER_PRINCIPAL}", _TOPIC, operation) in granted
    callers = [c["path"] for c in contract["runtime_dispatch"]["callers"]]
    assert (
        "src/omnimarket/nodes/node_lab_alarm_deliver_effect/runtime_unit_failure_alarm.py"
        in callers
    )
