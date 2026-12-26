# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delivery probe: one test alarm through the running delivery member, refused unless it arrives (OMN-26619).

The adapter test boots the real contract through ``wire_from_manifest`` on an in-memory bus, so the probe's request
and the completed event it waits for travel the topics the member is wired to. Only the bus and the delivery
backend are in memory.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.handlers.alarm_post_policy import fingerprint
from omnimarket.models.lab_alarm_delivery import (
    PROBE_CONDITION,
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    EnumDeliveryStep,
    EnumProbeStep,
    ModelAlarmDelivery,
    ModelDeliveryProbeRequest,
    ModelDeliveryProbeResult,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.bus_delivery_probe import (
    BusDeliveryProbe,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_delivery_probe import (
    HandlerLabAlarmDeliveryProbe,
    ModelProbeRuntime,
    probe_settings,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_lab_state_alarm_effect.handlers.channels import (
    AlarmSendRefusedError,
)
from omnimarket.nodes.node_lab_state_alarm_effect.handlers.slack_api import (
    SlackWebApi,
)

pytestmark = pytest.mark.unit

NODE_DIR = (
    Path(__file__).parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_lab_alarm_deliver_effect"
)
TAG = "dev-20261224-abc"
STAMP = "1700000000.000100"


def _result(
    request: ModelLabAlarmDeliveryRequest,
    *,
    channel: EnumDeliveryStep = EnumDeliveryStep.DELIVERED,
    ledger: EnumDeliveryStep = EnumDeliveryStep.DELIVERED,
    channel_ref: str = STAMP,
    failure: str = "",
) -> ModelLabAlarmDeliveryResult:
    return ModelLabAlarmDeliveryResult(
        correlation_id=request.correlation_id,
        condition=request.condition,
        outcome=EnumDeliveryOutcome.FAILED
        if failure
        else EnumDeliveryOutcome.DELIVERED,
        deliveries=tuple(
            ModelAlarmDelivery(
                key=alarm.key,
                channel=channel,
                channel_ref=channel_ref,
                ledger=ledger,
                failure=failure,
            )
            for alarm in request.alarms
        ),
        cleared=(),
        retried=(),
        state_kept=True,
        failure=failure,
    )


class FakeBus:
    def __init__(
        self,
        answer: Callable[
            [ModelLabAlarmDeliveryRequest], ModelLabAlarmDeliveryResult | None
        ],
    ) -> None:
        self._answer = answer
        self.requests: list[tuple[ModelLabAlarmDeliveryRequest, float]] = []
        self.published: list[ModelLabAlarmDeliveryRequest] = []

    async def request(
        self, request: ModelLabAlarmDeliveryRequest, *, timeout_s: float
    ) -> ModelLabAlarmDeliveryResult | None:
        self.requests.append((request, timeout_s))
        return self._answer(request)

    async def publish(self, request: ModelLabAlarmDeliveryRequest) -> None:
        self.published.append(request)


class FakePost:
    def __init__(self, *, present: bool | None = True, delete_error: str = "") -> None:
        self.present = present
        self.delete_error = delete_error
        self.deleted: list[str] = []

    def exists(self, message_ts: str) -> bool | None:
        return self.present

    def delete(self, message_ts: str) -> None:
        if self.delete_error:
            raise AlarmSendRefusedError(self.delete_error)
        self.deleted.append(message_ts)


async def _probe(
    bus: FakeBus, post: FakePost, tag: str = TAG
) -> ModelDeliveryProbeResult:
    handler = HandlerLabAlarmDeliveryProbe(
        build=lambda: ModelProbeRuntime(bus=bus, post=post, timeout_seconds=42.0)
    )
    return await handler.handle(
        ModelDeliveryProbeRequest(correlation_id="roll-1", image_tag=tag)
    )


async def test_delivered_probe_is_not_refused_and_deletes_its_post() -> None:
    bus, post = FakeBus(_result), FakePost()

    result = await _probe(bus, post)

    assert not result.refused, result.reason
    assert result.failed_step is None
    ((sent, timeout),) = bus.requests
    assert (sent.condition, sent.outcome, sent.write) == (
        PROBE_CONDITION,
        EnumDeliveryCondition.ALARM,
        True,
    )
    assert [a.subject for a in sent.alarms] == [TAG]
    assert timeout == 42.0
    assert post.deleted == [STAMP]
    assert result.post_deleted
    # The probe ends its own episode, so the delivery state does not grow by one per roll.
    (clear,) = bus.published
    assert (clear.condition, clear.outcome) == (
        PROBE_CONDITION,
        EnumDeliveryCondition.OK,
    )


async def test_no_completed_event_inside_the_time_refuses_at_completed() -> None:
    result = await _probe(FakeBus(lambda _: None), FakePost())

    assert result.refused
    assert result.failed_step is EnumProbeStep.COMPLETED
    assert "42" in result.reason


@pytest.mark.parametrize(
    ("kwargs", "step"),
    [
        (
            {"channel": EnumDeliveryStep.FAILED, "channel_ref": ""},
            EnumProbeStep.CHANNEL,
        ),
        ({"ledger": EnumDeliveryStep.FAILED}, EnumProbeStep.LEDGER),
        ({"ledger": EnumDeliveryStep.SUPPRESSED}, EnumProbeStep.LEDGER),
        ({"channel_ref": "policy:suppressed:quiet"}, EnumProbeStep.CHANNEL),
    ],
)
async def test_a_step_not_delivered_is_named(
    kwargs: Mapping[str, Any], step: EnumProbeStep
) -> None:
    post = FakePost()
    result = await _probe(FakeBus(lambda r: _result(r, **kwargs)), post)

    assert result.refused
    assert result.failed_step is step
    posted = kwargs.get("channel_ref", STAMP) == STAMP
    assert post.deleted == ([STAMP] if posted else [])


async def test_a_result_with_no_delivery_of_the_subject_refuses_at_channel() -> None:
    def empty(r: ModelLabAlarmDeliveryRequest) -> ModelLabAlarmDeliveryResult:
        return _result(r).model_copy(update={"deliveries": (), "failure": "no state"})

    result = await _probe(FakeBus(empty), FakePost())

    assert result.failed_step is EnumProbeStep.CHANNEL
    assert "no state" in result.reason


async def test_a_post_the_channel_does_not_return_refuses_at_channel() -> None:
    result = await _probe(FakeBus(_result), FakePost(present=False))

    assert result.failed_step is EnumProbeStep.CHANNEL


async def test_a_bus_that_cannot_be_reached_refuses_at_request() -> None:
    def down(_: ModelLabAlarmDeliveryRequest) -> None:
        raise RuntimeError("no broker")

    result = await _probe(FakeBus(down), FakePost())

    assert result.failed_step is EnumProbeStep.REQUEST
    assert "no broker" in result.reason


async def test_a_delete_refusal_is_reported_and_does_not_refuse_the_delivery() -> None:
    result = await _probe(FakeBus(_result), FakePost(delete_error="cant_delete"))

    assert not result.refused
    assert not result.post_deleted
    assert "cant_delete" in result.cleanup_failure


async def test_unbuildable_settings_refuse_and_send_nothing() -> None:
    def broken() -> ModelProbeRuntime:
        raise ValueError("the overlay names no delivery_probe block")

    result = await HandlerLabAlarmDeliveryProbe(build=broken).handle(
        ModelDeliveryProbeRequest(correlation_id="roll-1", image_tag=TAG)
    )

    assert result.failed_step is EnumProbeStep.SETTINGS
    assert "delivery_probe" in result.reason


async def test_two_probes_never_share_a_post_policy_fingerprint() -> None:
    """The post policy drops digits before comparing messages; two rolls must not read as one condition."""
    bus = FakeBus(_result)
    await _probe(bus, FakePost(), tag="build-1001")
    await _probe(bus, FakePost(), tag="build-1002")

    first, second = (r.alarms[0].detail for r, _ in bus.requests)
    assert fingerprint(first) != fingerprint(second)


def test_the_bus_and_the_time_are_declared_by_the_overlay() -> None:
    example = yaml.safe_load((NODE_DIR / "overlay.example.yaml").read_text())
    settings = probe_settings(ModelDeliveryOverlay.model_validate(example))
    declared = example["delivery_probe"]
    assert (settings.bus_lane, settings.timeout_seconds) == (
        declared["bus_lane"],
        declared["timeout_seconds"],
    )
    example.pop("delivery_probe")
    with pytest.raises(ValueError, match="delivery_probe"):
        probe_settings(ModelDeliveryOverlay.model_validate(example))


class _Ungrouped:
    """The in-memory bus with the group-less read the lane bus offers."""

    def __init__(self, bus: EventBusInmemory) -> None:
        self._bus = bus
        self._reads = 0

    async def publish(self, topic: str, key: bytes | None, value: bytes) -> None:
        await self._bus.publish(topic, key, value, None)

    async def subscribe(self, *args: Any, **kwargs: Any) -> Any:
        return await self._bus.subscribe(*args, **kwargs)

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[Any], Awaitable[None]]
    ) -> Callable[[], Awaitable[None]]:
        self._reads += 1
        return await self._bus.subscribe(
            topic, on_message=on_message, group_id=f"probe-read-{self._reads}"
        )


async def test_the_probe_reaches_the_wired_member_and_reads_its_completed_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roots = tmp_path / "roots"
    (roots / "node_lab_alarm_deliver_effect").mkdir(parents=True)
    example = yaml.safe_load((NODE_DIR / "overlay.example.yaml").read_text())
    example["state_path"] = str(tmp_path / "delivery-state.json")
    example.pop("post_policy", None)
    example.pop("post_policy_state_path", None)
    (roots / "node_lab_alarm_deliver_effect" / "overlay.yaml").write_text(
        yaml.safe_dump(example)
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(roots))
    manifest = discover_contracts_from_paths([NODE_DIR / "contract.yaml"])
    memory = EventBusInmemory(environment="probe", group="probe")
    await memory.start()
    engine = MessageDispatchEngine()
    report = await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=memory,
        environment="local",
    )
    assert report.total_wired == 1
    engine.freeze()

    @contextlib.asynccontextmanager
    async def opened() -> AsyncIterator[Any]:
        yield _Ungrouped(memory)

    bus = BusDeliveryProbe(open_bus=opened)
    request = ModelLabAlarmDeliveryRequest(
        correlation_id="probe-wired",
        condition=PROBE_CONDITION,
        outcome=EnumDeliveryCondition.ALARM,
        alarms=(
            {"condition": PROBE_CONDITION, "subject": TAG, "detail": "test alarm"},
        ),
    )
    result = await bus.request(request, timeout_s=20)
    await memory.close()

    assert result is not None, "no completed event came back"
    assert result.correlation_id == "probe-wired"
    (delivery,) = result.deliveries
    assert (delivery.channel, delivery.ledger) == (
        EnumDeliveryStep.DELIVERED,
        EnumDeliveryStep.DELIVERED,
    )


def test_delete_asks_the_channel_to_remove_that_one_message() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def http(
        url: str, body: bytes, headers: Mapping[str, str], timeout_s: int
    ) -> tuple[int, bytes]:
        calls.append((url, json.loads(body)))
        ok = len(calls) == 1
        return 200, json.dumps({"ok": ok, "error": "message_not_found"}).encode()

    class Credentials:
        def get(self, name: str) -> str | None:
            return f"value-of-{name}"

    api = SlackWebApi(
        credentials=Credentials(),
        token_ref="T",
        channel_ref="C",
        timeout_s=5,
        http=http,
    )
    api.delete(STAMP)
    url, payload = calls[0]
    assert re.search(r"chat\.delete$", url)
    assert payload == {"channel": "value-of-C", "ts": STAMP}
    with pytest.raises(AlarmSendRefusedError, match="message_not_found"):
        api.delete(STAMP)
