# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of node_pr_landing_worker_lease_effect (OMN-27680): contract topic in, one typed row out."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import yaml

from omnimarket.nodes.node_pr_landing_worker_lease_effect.handlers.handler_worker_lease import (
    HandlerWorkerLease,
)
from omnimarket.nodes.node_pr_landing_worker_lease_effect.models.model_worker_lease import (
    ModelWorkerLeaseRequest,
    ModelWorkerLeaseResult,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_pr_landing_worker_lease_effect/contract.yaml"
)


def test_golden_chain_command_topic_to_one_row_per_action() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert contract["event_bus"]["subscribe_topics"] == [
        "onex.cmd.omnimarket.pr-landing-worker-lease-requested.v1"
    ]
    head = "a" * 40
    result = HandlerWorkerLease(MagicMock()).handle(
        ModelWorkerLeaseRequest(
            operation="dispatch_worker",
            tick=16466,
            subject="acme/widget#7",
            head_sha=head,
            lease_id=1,
            live_head="b" * 40,
        )
    )
    assert (result.row.kind, result.row.outcome) == ("dispatch_worker", "head-moved")


def test_golden_chain_unregistered_port_raises_and_starts_nothing() -> None:
    container = MagicMock()
    container.get_service.side_effect = LookupError("no service registered")
    with pytest.raises(LookupError):
        HandlerWorkerLease(container).handle(
            ModelWorkerLeaseRequest(
                operation="dispatch_worker",
                tick=16466,
                subject="acme/widget#7",
                head_sha="a" * 40,
                lease_id=1,
            )
        )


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
        entry_point_name="node_pr_landing_worker_lease_effect",
        package_name="omnimarket",
        package_version="0.0.0",
    )
    assert discovered.handler_routing is not None
    routes = {r.operation: r for r in discovered.handler_routing.handlers}
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    command_topic = contract["runtime_dispatch"]["command_topic"]
    callback = _make_dispatch_callback(
        HandlerWorkerLease(MagicMock()),
        event_model=routes["dispatch_worker"].event_model,
    )

    bus = EventBusInmemory(environment="test", group="worker-lease")
    applier = DispatchResultApplier(
        event_bus=bus,
        output_topic=contract["terminal_event"],
        allowed_output_topics=contract["event_bus"]["publish_topics"],
    )
    received: list[ModelWorkerLeaseResult] = []

    async def on_completed(message: ModelEventMessage) -> None:
        envelope = ModelEventEnvelope[ModelWorkerLeaseResult].model_validate_json(
            message.value
        )
        received.append(envelope.payload)

    async def on_command(message: ModelEventMessage) -> None:
        await applier.apply(
            await callback(
                ModelEventEnvelope[object].model_validate_json(message.value)
            )
        )

    await bus.start()
    try:
        await bus.subscribe(
            "onex.evt.omnimarket.pr-landing-worker-lease-completed.v1",
            group_id="worker-lease-result",
            on_message=on_completed,
        )
        await bus.subscribe(
            command_topic, group_id="worker-lease-command", on_message=on_command
        )
        envelope = ModelEventEnvelope(
            payload=ModelWorkerLeaseRequest(
                operation="dispatch_worker",
                tick=16466,
                subject="acme/widget#7",
                head_sha="a" * 40,
                lease_id=1,
                live_head="b" * 40,
            ),
            correlation_id=uuid4(),
            envelope_timestamp=datetime.now(UTC),
            event_type="dispatch_worker",
            source_tool="worker-lease-golden-chain",
        )
        await bus.publish(
            command_topic, None, envelope.model_dump_json().encode(), None
        )
    finally:
        await bus.close()

    (completed,) = received
    assert (completed.row.kind, completed.row.outcome) == (
        "dispatch_worker",
        "head-moved",
    )
