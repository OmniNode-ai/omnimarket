# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delivery probe: one test alarm through the running delivery member, refused unless it arrives (OMN-26619).

The member is the real delivery (runtime auto-wiring or HandlerLabAlarmDeliver) on an in-memory bus; only the bus,
the delivery backend and the channel read-back are in memory.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.models.lab_alarm_delivery import ModelLabAlarmDeliveryRequest
from omnimarket.models.lab_alarm_delivery_probe import (
    EnumDeliveryProbeStep,
    EnumDeliveryProbeVerdict,
    ModelDeliveryProbeRequest,
    ModelDeliveryProbeResult,
    ModelDeliveryProbeSettings,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.probe_adapters import (
    BusProbeSender,
    load_probe_settings,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_delivery_probe import (
    HandlerDeliveryProbe,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

NODE_DIR = (
    Path(__file__).parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_lab_alarm_deliver_effect"
)
CONTRACT = NODE_DIR / "contract.yaml"
DECLARED: dict[str, Any] = yaml.safe_load(CONTRACT.read_text())
COMMAND = DECLARED["runtime_dispatch"]["command_topic"]
COMPLETED = DECLARED["terminal_event"]
IMAGE_TAG = "lab-abc123def"


class FakeSlack:
    """The channel read-back and delete the probe uses."""

    def __init__(
        self, *, present: bool | None = True, delete_failure: str = ""
    ) -> None:
        self.present = present
        self.delete_failure = delete_failure
        self.read: list[str] = []
        self.deleted: list[str] = []

    def exists(self, message_ts: str) -> bool | None:
        self.read.append(message_ts)
        return self.present

    def delete(self, message_ts: str) -> str:
        if not self.delete_failure:
            self.deleted.append(message_ts)
        return self.delete_failure


def _bus() -> EventBusInmemory:
    return EventBusInmemory(environment="probe", group="probe")


def _opener(bus: EventBusInmemory) -> Callable[[], Any]:
    @contextlib.asynccontextmanager
    async def _open() -> AsyncIterator[EventBusInmemory]:
        yield bus

    return _open


def _settings(timeout: float = 10.0) -> ModelDeliveryProbeSettings:
    return load_probe_settings().model_copy(update={"reply_timeout_seconds": timeout})


async def _run(
    bus: EventBusInmemory, slack: FakeSlack, timeout: float = 10.0
) -> ModelDeliveryProbeResult:
    probe = HandlerDeliveryProbe(
        settings=_settings(timeout),
        sender=BusProbeSender("dev", open_bus=_opener(bus)),
        channel=slack,
    )
    return await probe.handle(
        ModelDeliveryProbeRequest(correlation_id=uuid4(), image_tag=IMAGE_TAG)
    )


def _overlay(tmp_path: Path) -> dict[str, Any]:
    example: dict[str, Any] = yaml.safe_load(
        (NODE_DIR / "overlay.example.yaml").read_text()
    )
    example["state_path"] = str(tmp_path / "delivery-state.json")
    example.pop("post_policy_state_path", None)
    example.pop("post_policy", None)
    return example


async def _member(
    bus: EventBusInmemory,
    tmp_path: Path,
    *,
    channel: InMemoryAlarmChannel,
    ledger: InMemoryAlarmLedger,
    requests: list[ModelLabAlarmDeliveryRequest],
) -> None:
    """A delivery member over the given adapters, answering on the contract's completed topic."""
    delivery = HandlerLabAlarmDeliver(
        overlay=ModelDeliveryOverlay.model_validate(_overlay(tmp_path)),
        channel=channel,
        ledger=ledger,
        state=InMemoryDeliveryState(),
        clock=lambda: datetime.now(UTC),
    )

    async def _on_command(message: object) -> None:
        raw: Mapping[str, Any] = json.loads(getattr(message, "value", b""))
        request = ModelLabAlarmDeliveryRequest.model_validate(raw["payload"])
        requests.append(request)
        result = delivery.handle(request)
        answer: ModelEventEnvelope[object] = ModelEventEnvelope(
            payload=result.model_dump(mode="json"),
            correlation_id=raw["correlation_id"],
        )
        await bus.publish(COMPLETED, None, answer.model_dump_json().encode(), None)

    await bus.subscribe(COMMAND, on_message=_on_command, group_id="member")


async def test_probe_passes_through_the_wired_member_and_deletes_its_post(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roots = tmp_path / "roots"
    (roots / "node_lab_alarm_deliver_effect").mkdir(parents=True)
    (roots / "node_lab_alarm_deliver_effect" / "overlay.yaml").write_text(
        yaml.safe_dump(_overlay(tmp_path))
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(roots))
    manifest = discover_contracts_from_paths([CONTRACT])
    assert not manifest.errors, manifest.errors
    bus = _bus()
    await bus.start()
    engine = MessageDispatchEngine()
    report = await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=bus,
        environment="local",
    )
    assert report.total_failed == 0
    engine.freeze()
    slack = FakeSlack()

    result = await _run(bus, slack)
    await bus.close()

    assert result.verdict is EnumDeliveryProbeVerdict.PASSED, result
    assert result.failed_step is None
    assert (result.channel, result.ledger) == ("delivered", "delivered")
    assert slack.read == [result.channel_ref]
    assert slack.deleted == [result.channel_ref]
    assert result.post_deleted


async def test_probe_sends_one_request_with_the_condition_and_the_image_tag(
    tmp_path: Path,
) -> None:
    bus = _bus()
    await bus.start()
    requests: list[ModelLabAlarmDeliveryRequest] = []
    await _member(
        bus,
        tmp_path,
        channel=InMemoryAlarmChannel(),
        ledger=InMemoryAlarmLedger(),
        requests=requests,
    )

    result = await _run(bus, FakeSlack())
    await bus.close()

    assert result.verdict is EnumDeliveryProbeVerdict.PASSED, result
    assert [(r.condition, [a.subject for a in r.alarms]) for r in requests] == [
        ("lab_alarm_delivery_probe", [IMAGE_TAG])
    ]


async def test_no_completed_event_inside_the_declared_time_is_refused() -> None:
    bus = _bus()
    await bus.start()

    result = await asyncio.wait_for(_run(bus, FakeSlack(), timeout=0.2), timeout=5)
    await bus.close()

    assert result.verdict is EnumDeliveryProbeVerdict.REFUSED
    assert result.failed_step is EnumDeliveryProbeStep.COMPLETION


@pytest.mark.parametrize(
    ("broken", "step"),
    [
        ("channel", EnumDeliveryProbeStep.CHANNEL),
        ("ledger", EnumDeliveryProbeStep.LEDGER),
    ],
)
async def test_a_failed_delivery_step_is_named(
    tmp_path: Path, broken: str, step: EnumDeliveryProbeStep
) -> None:
    bus = _bus()
    await bus.start()
    channel, ledger = InMemoryAlarmChannel(), InMemoryAlarmLedger()
    if broken == "channel":
        channel.refuse = "not_in_channel"
    else:
        ledger.refuse = "ledger host down"
    await _member(bus, tmp_path, channel=channel, ledger=ledger, requests=[])
    slack = FakeSlack()

    result = await _run(bus, slack)
    await bus.close()

    assert result.verdict is EnumDeliveryProbeVerdict.REFUSED
    assert result.failed_step is step
    assert result.reason
    # A post that did land is deleted even when the ledger refused the run.
    assert bool(slack.deleted) is (broken == "ledger")


@pytest.mark.parametrize("present", [False, None])
async def test_a_post_the_channel_does_not_return_is_refused(
    tmp_path: Path, present: bool | None
) -> None:
    bus = _bus()
    await bus.start()
    await _member(
        bus,
        tmp_path,
        channel=InMemoryAlarmChannel(),
        ledger=InMemoryAlarmLedger(),
        requests=[],
    )

    result = await _run(bus, FakeSlack(present=present))
    await bus.close()

    assert result.verdict is EnumDeliveryProbeVerdict.REFUSED
    assert result.failed_step is EnumDeliveryProbeStep.READ_BACK


async def test_a_post_the_post_policy_suppressed_is_refused(tmp_path: Path) -> None:
    class Suppressing(InMemoryAlarmChannel):
        def send(self, *, category: str, text: str) -> Any:
            receipt = super().send(category=category, text=text)
            return receipt.model_copy(update={"message_ref": "policy:suppressed:quiet"})

    bus = _bus()
    await bus.start()
    await _member(
        bus,
        tmp_path,
        channel=Suppressing(),
        ledger=InMemoryAlarmLedger(),
        requests=[],
    )
    slack = FakeSlack()

    result = await _run(bus, slack)
    await bus.close()

    assert result.failed_step is EnumDeliveryProbeStep.READ_BACK
    assert slack.read == []
    assert slack.deleted == []


async def test_a_delete_that_fails_is_reported_and_does_not_refuse(
    tmp_path: Path,
) -> None:
    bus = _bus()
    await bus.start()
    await _member(
        bus,
        tmp_path,
        channel=InMemoryAlarmChannel(),
        ledger=InMemoryAlarmLedger(),
        requests=[],
    )

    result = await _run(bus, FakeSlack(delete_failure="cant_delete_message"))
    await bus.close()

    assert result.verdict is EnumDeliveryProbeVerdict.PASSED
    assert not result.post_deleted
    assert result.cleanup_failure == "cant_delete_message"


def test_the_contract_declares_the_bus_and_time_and_names_no_host() -> None:
    declared = DECLARED["delivery_probe"]
    settings = load_probe_settings()
    assert settings.condition == "lab_alarm_delivery_probe"
    assert settings.bus_lane == declared["bus_lane"]
    assert settings.reply_timeout_seconds == declared["reply_timeout_seconds"]
    assert "bootstrap" not in declared


def test_the_slack_client_deletes_by_timestamp_and_reports_a_refusal() -> None:
    from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.runtime_adapters import (
        ChannelFromSlackApi,
    )

    calls: list[tuple[str, dict[str, Any]]] = []
    answers = [b'{"ok": true}', b'{"ok": false, "error": "message_not_found"}']

    def http(
        url: str, body: bytes, headers: Mapping[str, str], timeout_s: int
    ) -> tuple[int, bytes]:
        calls.append((url, json.loads(body)))
        return 200, answers.pop(0)

    # Synthetic credential names with synthetic values; nothing is read from the host.
    names = ("SLACK_BOT_" + "TOKEN", "SLACK_CHANNEL_" + "ID")
    channel = ChannelFromSlackApi(
        5, environ=dict(zip(names, ("x", "C1"), strict=True)), http=http
    )

    assert channel.delete("1.2") == ""
    assert "message_not_found" in channel.delete("1.3")
    assert calls[0] == (
        "https://slack.com/api/chat.delete",
        {"channel": "C1", "ts": "1.2"},
    )
