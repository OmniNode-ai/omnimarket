# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delivery's command and completed topics over a declared bus lane (OMN-26619)."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import event_type_for
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus
from omnimarket.models.lab_alarm_delivery import (
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    load_topics,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import require_ungrouped

OpenBus = Callable[[], contextlib.AbstractAsyncContextManager[Any]]


class BusDeliveryProbe:
    """Publishes a delivery request and reads the completed event that carries its correlation id."""

    def __init__(self, *, open_bus: OpenBus) -> None:
        topics = load_topics()
        self._command_topic = topics["delivery_requested"]
        self._completed_topic = topics["delivery_completed"]
        self._open_bus = open_bus

    @classmethod
    def for_lane(cls, lane: str, workspace_root: Path) -> BusDeliveryProbe:
        return cls(
            open_bus=lambda: open_lane_bus(
                bus="kafka", lane=lane, kafka_bootstrap=None, root=workspace_root
            )
        )

    async def request(
        self, request: ModelLabAlarmDeliveryRequest, *, timeout_s: float
    ) -> ModelLabAlarmDeliveryResult | None:
        async with self._open_bus() as bus:
            answer: asyncio.Future[ModelLabAlarmDeliveryResult] = (
                asyncio.get_running_loop().create_future()
            )

            async def on_completed(message: Any) -> None:
                result = _result_of(message.value)
                if (
                    result is not None
                    and result.correlation_id == request.correlation_id
                    and not answer.done()
                ):
                    answer.set_result(result)

            # Group-less and subscribed before the publish: nothing is left on the broker.
            unsubscribe: Callable[[], Awaitable[None]] = await require_ungrouped(
                bus
            ).subscribe_ungrouped(self._completed_topic, on_completed)
            try:
                await self._send(bus, request)
                return await asyncio.wait_for(answer, timeout=timeout_s)
            except TimeoutError:
                return None
            finally:
                await unsubscribe()

    async def publish(self, request: ModelLabAlarmDeliveryRequest) -> None:
        async with self._open_bus() as bus:
            await self._send(bus, request)

    async def _send(self, bus: Any, request: ModelLabAlarmDeliveryRequest) -> None:
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=request.model_dump(mode="json"),
            correlation_id=uuid4(),
            event_type=event_type_for(self._command_topic),
        )
        # One key per condition: a probe and the clear after it stay in order.
        await bus.publish(
            self._command_topic,
            request.condition.encode("utf-8"),
            envelope.model_dump_json().encode("utf-8"),
        )


def _result_of(body: bytes) -> ModelLabAlarmDeliveryResult | None:
    """The delivery result an event carries; None for anything else on the topic."""
    try:
        raw = json.loads(body)
        return ModelLabAlarmDeliveryResult.model_validate(raw["payload"])
    except (ValueError, KeyError, TypeError, ValidationError):
        return None


__all__ = ["BusDeliveryProbe"]
