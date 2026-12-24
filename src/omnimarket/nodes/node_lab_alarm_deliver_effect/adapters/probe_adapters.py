# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delivery probe's bus side and contract settings (OMN-26619)."""

from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from importlib import resources
from typing import Any
from uuid import UUID

import yaml

from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller
from omnimarket.models.lab_alarm_delivery import (
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.models.lab_alarm_delivery_probe import ModelDeliveryProbeSettings
from omnimarket.models.scm.model_scm_command import ModelScmTopics

_PACKAGE = "omnimarket.nodes.node_lab_alarm_deliver_effect"


def _contract() -> dict[str, Any]:
    source = resources.files(_PACKAGE) / "contract.yaml"
    loaded: dict[str, Any] = yaml.safe_load(source.read_text(encoding="utf-8"))
    return loaded


def load_probe_settings() -> ModelDeliveryProbeSettings:
    declared = dict(_contract()["delivery_probe"])
    declared.pop("handler")
    return ModelDeliveryProbeSettings.model_validate(declared)


def _lane_bus(bus_lane: str) -> AbstractAsyncContextManager[Any]:
    return open_lane_bus(
        bus="kafka",
        lane=bus_lane,
        kafka_bootstrap=None,
        root=workspace_root(os.environ),
    )


class BusProbeSender:
    """Publishes the request on the delivery's command topic and waits for its completed event."""

    def __init__(
        self,
        bus_lane: str,
        *,
        open_bus: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    ) -> None:
        self._open_bus = open_bus or (lambda: _lane_bus(bus_lane))

    async def send(
        self,
        command: ModelLabAlarmDeliveryRequest,
        *,
        correlation_id: UUID,
        timeout_seconds: float,
    ) -> ModelLabAlarmDeliveryResult:
        contract = _contract()
        topics = ModelScmTopics(
            command=contract["runtime_dispatch"]["command_topic"],
            success=contract["terminal_event"],
        )
        async with self._open_bus() as bus:
            terminal = await ScmBusCaller(bus).call_topics(
                topics=topics,
                request=command,
                correlation_id=correlation_id,
                timeout_s=timeout_seconds,
            )
        return ModelLabAlarmDeliveryResult.model_validate(terminal.payload)


__all__ = ["BusProbeSender", "load_probe_settings"]
