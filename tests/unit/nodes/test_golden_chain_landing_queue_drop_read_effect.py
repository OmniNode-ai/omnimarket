# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of node_landing_queue_drop_read_effect (OMN-27679): contract topic in, one typed row out."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import yaml

from omnimarket.nodes.node_landing_queue_drop_read_effect.handlers.handler_landing_queue_drop_read import (
    HandlerLandingQueueDropRead,
)
from omnimarket.nodes.node_landing_queue_drop_read_effect.models.model_landing_queue_drop_read import (
    ModelLandingQueueDropReadRequest,
    ModelLandingQueueDropReadResult,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_landing_queue_drop_read_effect/contract.yaml"
)


def test_golden_chain_contract_subscribe_topics() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert contract["event_bus"]["subscribe_topics"] == [
        "onex.cmd.omnimarket.landing-queue-drop-read-requested.v1"
    ]


def test_golden_chain_live_read_with_no_drop_passes_through_unchanged() -> None:
    container = MagicMock()
    correlation_id = uuid4()
    live = {"acme/widget#7": {"head_sha": "a" * 40}}
    result = HandlerLandingQueueDropRead(container).handle(
        ModelLandingQueueDropReadRequest(
            correlation_id=correlation_id,
            live=live,
            bases={},
        )
    )
    assert isinstance(result, ModelLandingQueueDropReadResult)
    assert result.correlation_id == correlation_id
    assert result.live == live
    assert result.unread == {}
    container.get_service.assert_not_called()


async def test_golden_chain_command_over_the_bus_answers_on_the_completed_topic() -> (
    None
):
    from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
    from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
    from omnibase_infra.event_bus.models.model_event_message import ModelEventMessage
    from omnibase_infra.runtime.auto_wiring.discovery import _parse_contract
    from omnibase_infra.runtime.auto_wiring.handler_wiring import (
        _make_dispatch_callback,
    )
    from omnibase_infra.runtime.service_dispatch_result_applier import (
        DispatchResultApplier,
    )

    discovered = _parse_contract(
        contract_path=CONTRACT,
        entry_point_name="node_landing_queue_drop_read_effect",
        package_name="omnimarket",
        package_version="0.0.0",
    )
    assert discovered.handler_routing is not None
    routes = {r.operation: r for r in discovered.handler_routing.handlers}
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    command_topic = contract["runtime_dispatch"]["command_topic"]
    callback = _make_dispatch_callback(
        HandlerLandingQueueDropRead(MagicMock()),
        event_model=routes["read"].event_model,
    )

    bus = EventBusInmemory(environment="test", group="landing-queue-drop-read")
    applier = DispatchResultApplier(
        event_bus=bus,
        output_topic=contract["runtime_dispatch"]["terminal_events"]["success"],
        allowed_output_topics=contract["event_bus"]["publish_topics"],
    )
    received: list[ModelLandingQueueDropReadResult] = []

    async def on_completed(message: ModelEventMessage) -> None:
        envelope = ModelEventEnvelope[
            ModelLandingQueueDropReadResult
        ].model_validate_json(message.value)
        received.append(envelope.payload)

    async def on_command(message: ModelEventMessage) -> None:
        await applier.apply(
            await callback(
                ModelEventEnvelope[object].model_validate_json(message.value)
            )
        )

    correlation_id = uuid4()
    await bus.start()
    try:
        await bus.subscribe(
            "onex.evt.omnimarket.landing-queue-drop-read-completed.v1",
            group_id="landing-queue-drop-read-result",
            on_message=on_completed,
        )
        await bus.subscribe(
            command_topic,
            group_id="landing-queue-drop-read-command",
            on_message=on_command,
        )
        envelope = ModelEventEnvelope(
            payload=ModelLandingQueueDropReadRequest(
                correlation_id=correlation_id,
                live={},
                bases={},
            ),
            correlation_id=correlation_id,
            envelope_timestamp=datetime.now(UTC),
            event_type="read",
            source_tool="landing-queue-drop-read-golden-chain",
        )
        await bus.publish(
            command_topic, None, envelope.model_dump_json().encode(), None
        )
    finally:
        await bus.close()

    (completed,) = received
    assert completed.correlation_id == correlation_id
    assert completed.live == {}
    assert completed.unread == {}
