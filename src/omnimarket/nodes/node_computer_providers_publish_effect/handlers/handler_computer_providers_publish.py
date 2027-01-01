# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publishes a computer's provider list or its sign-out (OMN-28737 AC10).

onex-api calls this for ``/v1/tenants/me/computers``. Both go to one topic with
one key for each computer, so they keep their order. Nothing here writes to a
database; ``node_projection_tenant_credentials`` stores the row.
"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import lru_cache
from importlib.resources import files
from typing import Any, Protocol, cast

import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.models.model_computer_providers import (
    ModelComputerProvidersLimits,
    ModelComputerProvidersPublished,
    ModelComputerProvidersPublishSettings,
    ModelComputerProvidersReport,
    ModelComputerProvidersReportedEvent,
)
from omnimarket.projection.credential_publisher import _build_event_bus

_SOURCE_TOOL = "omnimarket-computer-providers-intake"


class ProtocolComputerProvidersEventBus(Protocol):
    """What this publisher needs from the bus (EventBusKafka has it)."""

    async def start(self) -> None: ...

    async def close(self) -> None: ...

    async def publish_envelope(
        self, envelope: ModelEventEnvelope[Any], topic: str, *, key: bytes | None = None
    ) -> None: ...


#: The key of the bus in the container.
BUS_PROTOCOL: type[Any] = ProtocolComputerProvidersEventBus


class HandlerComputerProvidersPublish:
    """Puts one list or one sign-out on the topic, under the key of its computer."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    async def handle(
        self, request: ModelComputerProvidersReportedEvent
    ) -> ModelComputerProvidersPublished:
        topic = self._container.get_service(ModelComputerProvidersPublishSettings).topic
        bus: ProtocolComputerProvidersEventBus = self._container.get_service(
            BUS_PROTOCOL
        )
        await bus.publish_envelope(
            ModelEventEnvelope(
                payload=request,
                envelope_timestamp=request.reported_at,
                source_tool=_SOURCE_TOOL,
                event_type=topic,
            ),
            topic,
            key=f"{request.tenant_id}:{request.computer_id}".encode(),
        )
        return ModelComputerProvidersPublished(reported_at=request.reported_at)


def _section(node: str, section: str) -> Any:
    text = files("omnimarket.nodes").joinpath(node, "contract.yaml").read_text("utf-8")
    return yaml.safe_load(text)[section]


@lru_cache(maxsize=1)
def computer_providers_limits() -> ModelComputerProvidersLimits:
    """The limits that onex-api and the node that stores the row both keep to."""
    return ModelComputerProvidersLimits.model_validate(
        _section("node_projection_tenant_credentials", "computer_providers")["limits"]
    )


@lru_cache(maxsize=1)
def _publish_settings() -> ModelComputerProvidersPublishSettings:
    (topic,) = _section("node_computer_providers_publish_effect", "event_bus")[
        "publish_topics"
    ]
    return ModelComputerProvidersPublishSettings(topic=topic)


async def publish_computer_providers(
    report: ModelComputerProvidersReport,
    *,
    tenant_id: str,
    computer_id: str,
    event_bus: ProtocolComputerProvidersEventBus | None = None,
) -> datetime:
    """Publish the full list of one computer; returns the time the server gave it."""
    return await _publish(
        ModelComputerProvidersReportedEvent(
            tenant_id=tenant_id,
            computer_id=computer_id,
            reported_at=datetime.now(UTC),
            computer_name=report.computer_name,
            providers=report.providers,
        ),
        event_bus,
    )


async def publish_computer_signed_out(
    *,
    tenant_id: str,
    computer_id: str,
    event_bus: ProtocolComputerProvidersEventBus | None = None,
) -> datetime:
    """Publish that the computer signed out; its list goes away."""
    return await _publish(
        ModelComputerProvidersReportedEvent(
            tenant_id=tenant_id,
            computer_id=computer_id,
            reported_at=datetime.now(UTC),
            signed_out=True,
        ),
        event_bus,
    )


async def _publish(
    event: ModelComputerProvidersReportedEvent,
    event_bus: ProtocolComputerProvidersEventBus | None,
) -> datetime:
    bus = event_bus or cast(ProtocolComputerProvidersEventBus, _build_event_bus())
    container = ModelONEXContainer()
    await container.service_registry.register_instance(
        interface=ModelComputerProvidersPublishSettings, instance=_publish_settings()
    )
    await container.service_registry.register_instance(
        interface=BUS_PROTOCOL, instance=bus
    )
    handler = HandlerComputerProvidersPublish(container)
    if event_bus is None:
        await bus.start()
    try:
        published = await handler.handle(event)
    finally:
        if event_bus is None:
            await bus.close()
    return published.reported_at
