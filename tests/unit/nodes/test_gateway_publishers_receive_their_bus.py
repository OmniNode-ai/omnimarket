# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three gateway publishers receive their bus from an injected provider and build none."""

from __future__ import annotations

import inspect
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.protocols import ProtocolEventBusLike

from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers import (
    publisher_dead_letter,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.publisher_dead_letter import (
    KafkaDeadLetterPublisher,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.protocols.protocol_gateway_terminal_store import (
    GatewayTerminalPublishError,
)
from omnimarket.nodes.node_github_webhook_ingress_effect.handlers import (
    http_dependencies,
)
from omnimarket.nodes.node_github_webhook_ingress_effect.handlers.http_dependencies import (
    KafkaWebhookPublisher,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers import publisher_bus
from omnimarket.nodes.node_workflow_gateway_effect.handlers.publisher_bus import (
    KafkaWorkflowPublisher,
)
from omnimarket.nodes.node_workflow_gateway_effect.protocols.protocol_workflow_publisher import (
    WorkflowPublishError,
)
from omnimarket.protocols.protocol_event_bus_provider import (
    BusNotConfiguredError,
    ProtocolEventBusProvider,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.cmd.test.gateway-publisher.v1"


class _Provider:
    """Supplies one in-memory bus, or refuses as an unconfigured broker does."""

    def __init__(self, bus: ProtocolEventBusLike | None) -> None:
        self._bus = bus
        self.closed = 0

    async def get_bus(self) -> ProtocolEventBusLike:
        if self._bus is None:
            raise BusNotConfiguredError("broker is not configured")
        return self._bus

    async def close(self) -> None:
        self.closed += 1


def _envelope_wire() -> dict[str, Any]:
    envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
        payload={"hello": "world"},
        correlation_id=uuid.uuid4(),
        envelope_timestamp=datetime.now(UTC),
    )
    return json.loads(envelope.model_dump_json())


async def _collect(bus: EventBusInmemory) -> tuple[list[bytes], Callable[[], Any]]:
    received: list[bytes] = []

    async def receive(message: Any) -> None:
        received.append(message.value)

    unsubscribe = await bus.subscribe(
        TOPIC, group_id="gateway-test", on_message=receive
    )
    return received, unsubscribe


def test_provider_port_is_satisfied_structurally() -> None:
    assert isinstance(_Provider(None), ProtocolEventBusProvider)


async def test_workflow_publisher_publishes_to_the_injected_bus() -> None:
    bus = EventBusInmemory(environment="test", group="gateway-test")
    await bus.start()
    received, unsubscribe = await _collect(bus)
    provider = _Provider(bus)
    publisher = KafkaWorkflowPublisher(bus_provider=provider, timeout_seconds=5)
    wire = _envelope_wire()
    try:
        await publisher.publish(topic=TOPIC, key="k", wire=wire)
        assert json.loads(received[0])["payload"] == wire["payload"]
        await publisher.close()
        assert provider.closed == 1
    finally:
        await unsubscribe()
        await bus.close()


async def test_workflow_publisher_maps_an_unconfigured_broker() -> None:
    publisher = KafkaWorkflowPublisher(bus_provider=_Provider(None), timeout_seconds=5)
    with pytest.raises(WorkflowPublishError) as raised:
        await publisher.publish(topic=TOPIC, key="k", wire=_envelope_wire())
    assert raised.value.args[0] == "broker is not configured"


async def test_webhook_publisher_publishes_to_the_injected_bus() -> None:
    bus = EventBusInmemory(environment="test", group="gateway-test")
    await bus.start()
    received, unsubscribe = await _collect(bus)
    provider = _Provider(bus)
    publisher = KafkaWebhookPublisher(provider)
    wire = _envelope_wire()
    try:
        await publisher.publish(topic=TOPIC, key=b"k", value=json.dumps(wire).encode())
        assert json.loads(received[0])["payload"] == wire["payload"]
        await publisher.close()
        assert provider.closed == 1
    finally:
        await unsubscribe()
        await bus.close()


async def test_webhook_publisher_maps_an_unconfigured_broker() -> None:
    publisher = KafkaWebhookPublisher(_Provider(None))
    with pytest.raises(RuntimeError, match="webhook broker overlay is not configured"):
        await publisher.publish(topic=TOPIC, key=b"k", value=b"{}")


async def test_dead_letter_publisher_publishes_to_the_injected_bus() -> None:
    bus = EventBusInmemory(environment="test", group="gateway-test")
    await bus.start()
    received, unsubscribe = await _collect(bus)
    provider = _Provider(bus)
    publisher = KafkaDeadLetterPublisher(bus_provider=provider, timeout_seconds=5)
    try:
        await publisher.publish(topic=TOPIC, key="k", record={"b": 1, "a": 2})
        assert received == [b'{"a": 2, "b": 1}']
        await publisher.close()
        assert provider.closed == 1
    finally:
        await unsubscribe()
        await bus.close()


async def test_dead_letter_publisher_maps_an_unconfigured_broker() -> None:
    publisher = KafkaDeadLetterPublisher(
        bus_provider=_Provider(None), timeout_seconds=5
    )
    with pytest.raises(GatewayTerminalPublishError) as raised:
        await publisher.publish(topic=TOPIC, key="k", record={})
    assert raised.value.args[0] == "broker is not configured"


@pytest.mark.parametrize(
    "module", [publisher_bus, http_dependencies, publisher_dead_letter]
)
def test_publisher_modules_build_no_bus(module: Any) -> None:
    assert "EventBusKafka" not in inspect.getsource(module)
