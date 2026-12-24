# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One test alarm through the running delivery member, refused unless it arrives (OMN-26619).

The probe publishes one request on the delivery's declared command topic, waits for the completed event of that
request and reads the test post back from the channel. It is refused, naming the failed step, unless the delivery
reads channel delivered and ledger delivered inside the contract's declared time. A test post that landed is
deleted again, whatever the verdict. The bus lane and both times are the contract's ``delivery_probe`` block,
handed in with the bus and channel ports (the node's ``__main__`` entry point composes them).

The delivery member is the other side of the bus, so this handler is not routed by the runtime: a lab roll step
calls it after a roll.
"""

from __future__ import annotations

import asyncio

from pydantic import ValidationError

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryStep,
    ModelAlarmDelivery,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.models.lab_alarm_delivery_probe import (
    EnumDeliveryProbeStep,
    EnumDeliveryProbeVerdict,
    ModelDeliveryProbeRequest,
    ModelDeliveryProbeResult,
    ModelDeliveryProbeSettings,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    ProtocolProbeChannel,
    ProtocolProbeSender,
)

#: The message reference the post policy answers with when it kept a message from posting.
_POLICY_REF = "policy:"


class HandlerDeliveryProbe:
    """Send one test alarm to the running member and say whether it arrived."""

    def __init__(
        self,
        *,
        settings: ModelDeliveryProbeSettings,
        sender: ProtocolProbeSender,
        channel: ProtocolProbeChannel,
    ) -> None:
        self._settings = settings
        self._sender = sender
        self._channel = channel

    async def handle(
        self, request: ModelDeliveryProbeRequest
    ) -> ModelDeliveryProbeResult:
        settings = self._settings
        try:
            completed = await self._send(settings, request)
        except TimeoutError:
            return self._refused(
                request,
                EnumDeliveryProbeStep.COMPLETION,
                "no completed event of the request inside "
                f"{settings.reply_timeout_seconds:g}s",
            )
        except ValidationError as exc:
            return self._refused(
                request,
                EnumDeliveryProbeStep.COMPLETION,
                f"the completed event is unreadable: {exc.error_count()} errors",
            )
        except Exception as exc:  # fallback-ok: a bus failure is a refused probe
            return self._refused(
                request,
                EnumDeliveryProbeStep.REQUEST,
                f"{type(exc).__name__}: {exc}"[:300],
            )
        return await self._judge(settings, request, completed)

    async def _send(
        self,
        settings: ModelDeliveryProbeSettings,
        request: ModelDeliveryProbeRequest,
    ) -> ModelLabAlarmDeliveryResult:
        command = ModelLabAlarmDeliveryRequest(
            correlation_id=str(request.correlation_id),
            condition=settings.condition,
            outcome=EnumDeliveryCondition.ALARM,
            alarms=(
                ModelLabAlarm(
                    condition=settings.condition,
                    subject=request.image_tag,
                    detail="test alarm of the delivery probe; no action needed",
                ),
            ),
            evidence="delivery probe after a lab roll",
        )
        return await self._sender.send(
            command,
            correlation_id=request.correlation_id,
            timeout_seconds=settings.reply_timeout_seconds,
        )

    async def _judge(
        self,
        settings: ModelDeliveryProbeSettings,
        request: ModelDeliveryProbeRequest,
        completed: ModelLabAlarmDeliveryResult,
    ) -> ModelDeliveryProbeResult:
        key = f"{settings.condition}:{request.image_tag}"
        found = next((d for d in completed.deliveries if d.key == key), None)
        if found is None:
            return self._refused(
                request,
                EnumDeliveryProbeStep.CHANNEL,
                f"the run delivered nothing for the test alarm: {completed.failure}",
            )
        if found.channel is not EnumDeliveryStep.DELIVERED:
            return self._refused(
                request,
                EnumDeliveryProbeStep.CHANNEL,
                found.failure or f"channel read {found.channel.value}",
                found,
            )
        ref = found.channel_ref
        if not ref or ref.startswith(_POLICY_REF):
            return self._refused(
                request,
                EnumDeliveryProbeStep.READ_BACK,
                f"nothing was posted: channel reference {ref or 'is empty'}",
                found,
            )
        present = await asyncio.to_thread(self._channel.exists, ref)
        cleanup_failure = await asyncio.to_thread(self._channel.delete, ref)
        cleanup = {
            "post_deleted": not cleanup_failure,
            "cleanup_failure": cleanup_failure,
        }
        if present is not True:
            return self._refused(
                request,
                EnumDeliveryProbeStep.READ_BACK,
                "the channel could not be read"
                if present is None
                else "the channel does not return the post",
                found,
            ).model_copy(update=cleanup)
        if found.ledger is not EnumDeliveryStep.DELIVERED:
            return self._refused(
                request,
                EnumDeliveryProbeStep.LEDGER,
                found.failure or f"ledger read {found.ledger.value}",
                found,
            ).model_copy(update=cleanup)
        return ModelDeliveryProbeResult(
            correlation_id=request.correlation_id,
            image_tag=request.image_tag,
            verdict=EnumDeliveryProbeVerdict.PASSED,
            channel=found.channel.value,
            ledger=found.ledger.value,
            channel_ref=ref,
        ).model_copy(update=cleanup)

    @staticmethod
    def _refused(
        request: ModelDeliveryProbeRequest,
        step: EnumDeliveryProbeStep,
        reason: str,
        delivery: ModelAlarmDelivery | None = None,
    ) -> ModelDeliveryProbeResult:
        return ModelDeliveryProbeResult(
            correlation_id=request.correlation_id,
            image_tag=request.image_tag,
            verdict=EnumDeliveryProbeVerdict.REFUSED,
            failed_step=step,
            reason=reason,
            channel=delivery.channel.value if delivery else "",
            ledger=delivery.ledger.value if delivery else "",
            channel_ref=delivery.channel_ref if delivery else "",
        )


__all__ = ["HandlerDeliveryProbe"]
