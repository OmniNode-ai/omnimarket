# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# unimported-handler-allow: HandlerLabAlarmDeliveryProbe is bound by contract.yaml probe_binding; the lab roll calls it
"""Send one test alarm through the running delivery member and refuse unless it arrives (OMN-26619).

The probe publishes one ``lab_alarm_delivery_probe`` alarm whose subject is the rolled image tag on the delivery's
command topic, waits for the completed event of that request, and refuses, naming the failed step, unless both the
channel and the ledger step read delivered inside the time the node overlay declares. It then removes its own test post
and ends its own episode. The bus lane is the node overlay's; neither a host nor a time is written here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from omnimarket.models.lab_alarm_delivery import (
    PROBE_CONDITION,
    EnumDeliveryCondition,
    EnumDeliveryStep,
    EnumProbeStep,
    ModelAlarmDelivery,
    ModelDeliveryProbeRequest,
    ModelDeliveryProbeResult,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.bus_delivery_probe import (
    BusDeliveryProbe,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.runtime_adapters import (
    ChannelFromSlackApi,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    ModelDeliveryOverlay,
    ModelDeliveryProbeSettings,
    load_overlay,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    ProtocolDeliveryProbeBus,
    ProtocolProbePost,
)

#: A message reference the post policy answers when it posted nothing to the channel.
_NOT_POSTED = "policy:"
#: Digits to letters: the post policy drops digits when it compares two messages.
_LETTERS = str.maketrans("0123456789", "ghijklmnop")


@dataclass(frozen=True)
class ModelProbeRuntime:
    """What one probe run is wired to."""

    bus: ProtocolDeliveryProbeBus
    post: ProtocolProbePost
    timeout_seconds: float


def probe_settings(overlay: ModelDeliveryOverlay) -> ModelDeliveryProbeSettings:
    """The running member's bus lane and the completed event's time, from the node's overlay."""
    if overlay.delivery_probe is None:
        raise ValueError(
            "the overlay names no delivery_probe block with bus_lane and timeout_seconds"
        )
    return overlay.delivery_probe


def _build_from_overlay() -> ModelProbeRuntime:
    overlay = load_overlay()
    if overlay.backend != "runtime":
        raise ValueError(
            f"the overlay backend is {overlay.backend}: no member to probe"
        )
    settings = probe_settings(overlay)
    return ModelProbeRuntime(
        bus=BusDeliveryProbe.for_lane(
            settings.bus_lane, Path(overlay.ledger.workspace_root)
        ),
        post=ChannelFromSlackApi(overlay.channel.timeout_seconds),
        timeout_seconds=settings.timeout_seconds,
    )


class HandlerLabAlarmDeliveryProbe:
    """One test alarm through the running delivery member, refused unless channel and ledger took it."""

    def __init__(
        self, *, build: Callable[[], ModelProbeRuntime] = _build_from_overlay
    ) -> None:
        self._build = build

    async def handle(
        self, request: ModelDeliveryProbeRequest
    ) -> ModelDeliveryProbeResult:
        try:
            runtime = self._build()
        except Exception as exc:  # any unbuildable port is a refusal the roll can read
            return _refused(request, EnumProbeStep.SETTINGS, _why(exc))
        alarm = ModelLabAlarm(
            condition=PROBE_CONDITION,
            subject=request.image_tag,
            detail=(
                "test alarm of the delivery probe after a roll, "
                f"run {uuid4().hex.translate(_LETTERS)}; no action is needed"
            ),
        )
        sent = ModelLabAlarmDeliveryRequest(
            correlation_id=str(uuid4()),
            condition=PROBE_CONDITION,
            outcome=EnumDeliveryCondition.ALARM,
            alarms=(alarm,),
            evidence=f"delivery probe {request.correlation_id}",
        )
        try:
            answer = await runtime.bus.request(sent, timeout_s=runtime.timeout_seconds)
        except Exception as exc:  # a bus that cannot be used is a refusal too
            return _refused(request, EnumProbeStep.REQUEST, _why(exc))
        if answer is None:
            result = _refused(
                request,
                EnumProbeStep.COMPLETED,
                f"no completed event within {runtime.timeout_seconds:g}s",
            )
        else:
            result = _judge(request, alarm, answer, runtime.post)
        return await _clean_up(result, runtime)


def _why(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


def _refused(
    request: ModelDeliveryProbeRequest, step: EnumProbeStep, reason: str
) -> ModelDeliveryProbeResult:
    return ModelDeliveryProbeResult(
        correlation_id=request.correlation_id,
        image_tag=request.image_tag,
        refused=True,
        failed_step=step,
        reason=reason,
    )


def _judge(
    request: ModelDeliveryProbeRequest,
    alarm: ModelLabAlarm,
    answer: ModelLabAlarmDeliveryResult,
    post: ProtocolProbePost,
) -> ModelDeliveryProbeResult:
    delivery = next((d for d in answer.deliveries if d.key == alarm.key), None)
    if delivery is None:
        return _refused(
            request,
            EnumProbeStep.CHANNEL,
            f"the result carries no delivery of the test alarm: {answer.failure}",
        )
    step, reason = _failed_step(delivery, post)
    return ModelDeliveryProbeResult(
        correlation_id=request.correlation_id,
        image_tag=request.image_tag,
        refused=step is not None,
        failed_step=step,
        reason=reason,
        channel=delivery.channel,
        ledger=delivery.ledger,
        channel_ref=delivery.channel_ref,
    )


def _failed_step(
    delivery: ModelAlarmDelivery, post: ProtocolProbePost
) -> tuple[EnumProbeStep | None, str]:
    if delivery.channel is not EnumDeliveryStep.DELIVERED:
        return (
            EnumProbeStep.CHANNEL,
            f"channel read {delivery.channel.value}: {delivery.failure}",
        )
    if delivery.channel_ref.startswith(_NOT_POSTED):
        return EnumProbeStep.CHANNEL, f"nothing was posted: {delivery.channel_ref}"
    if post.exists(delivery.channel_ref) is False:
        return EnumProbeStep.CHANNEL, "the channel does not return the post"
    if delivery.ledger is not EnumDeliveryStep.DELIVERED:
        return (
            EnumProbeStep.LEDGER,
            f"ledger read {delivery.ledger.value}: {delivery.failure}",
        )
    return None, ""


async def _clean_up(
    result: ModelDeliveryProbeResult, runtime: ModelProbeRuntime
) -> ModelDeliveryProbeResult:
    """Delete the test post and end the probe's episode; a failure here is reported, never hidden."""
    failures: list[str] = []
    deleted = False
    if result.channel_ref and not result.channel_ref.startswith(_NOT_POSTED):
        try:
            runtime.post.delete(result.channel_ref)
            deleted = True
        except Exception as exc:  # the delivery's verdict stands without the delete
            failures.append(f"delete: {_why(exc)}")
    try:
        await runtime.bus.publish(
            ModelLabAlarmDeliveryRequest(
                correlation_id=str(uuid4()),
                condition=PROBE_CONDITION,
                outcome=EnumDeliveryCondition.OK,
            )
        )
    except Exception as exc:  # the delivery's verdict stands without the clear
        failures.append(f"clear: {_why(exc)}")
    return result.model_copy(
        update={"post_deleted": deleted, "cleanup_failure": "; ".join(failures)}
    )


__all__ = [
    "HandlerLabAlarmDeliveryProbe",
    "ModelProbeRuntime",
    "probe_settings",
]
