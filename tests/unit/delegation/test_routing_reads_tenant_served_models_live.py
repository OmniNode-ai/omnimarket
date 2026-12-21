# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28105 AC2: the routing reducer the engine runs selects the model a tenant machine serves.

The reducer's own contract is wired into the dispatch engine over the runtime's in-memory bus, a routing request is
published on that bus and the published routing decision is read back from it, so what is tested is the handler the
running runtime builds and not one a test constructed with a list.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.models.model_event_message import ModelEventMessage
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

import omnimarket
from omnimarket.handlers.plugin_bus_record_reader import PluginBusRecordReader
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_ROUTING_REQUEST,
)
from omnimarket.nodes.node_delegation_routing_reducer import (
    routing_intent_decider,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_routing_intent,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.routing.tenant_overlay_resolver import TENANT_OVERLAY_TABLE
from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1, T2
from tests.nodes.node_gateway_batch_pull_effect.fakes import Bus, plugin_config

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

PROVIDER_MODEL = "provider-model-a"
OWN_MODEL = "tenant-own-model"
CONTRACT = (
    Path(omnimarket.__file__).parent
    / "nodes"
    / "node_delegation_routing_reducer"
    / "contract.yaml"
)


@pytest.fixture(autouse=True)
def _tenant_overlays(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both tenants hold a provider key; the lane's overlay table is an in-memory one."""
    db = InmemoryDatabaseAdapter()
    for tenant_id in (T1, T2):
        db.upsert(
            TENANT_OVERLAY_TABLE,
            "tenant_id,task_type",
            {
                "tenant_id": tenant_id,
                "task_type": "research",
                "backend_id": "tenant-provider",
                "provider": "fixture-provider",
                "endpoint_url": "https://provider.test/v1/chat/completions",
                "model_name": PROVIDER_MODEL,
                "secret_ref": "tenant-key-ref",
                "timeout_ms": 30000,
                "max_tokens": 4096,
            },
        )
    monkeypatch.setattr(routing_intent_decider, "resolve_tenant_overlay_db", lambda: db)
    return


async def _selected_model(
    bus: Bus, tenant_id: str, *, with_reader: bool = True
) -> object:
    """The model of the routing decision the engine publishes for one request of ``tenant_id``."""
    container = ModelONEXContainer()
    if with_reader:
        await PluginBusRecordReader().wire_handlers(
            plugin_config(container, bus.event_bus)
        )
    correlation_id = uuid4()
    decision: asyncio.Future[object] = asyncio.get_running_loop().create_future()

    async def collect(message: ModelEventMessage) -> None:
        envelope = ModelEventEnvelope[object].model_validate_json(message.value)
        if envelope.correlation_id == correlation_id and not decision.done():
            decision.set_result(envelope.payload)

    await bus.event_bus.subscribe(
        handler_routing_intent.TOPIC_ROUTING_DECISION,
        group_id=str(correlation_id),
        on_message=collect,
    )
    manifest = discover_contracts_from_paths([CONTRACT])
    assert not manifest.errors
    engine = MessageDispatchEngine()
    await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=bus.event_bus,
        container=container,
        environment="local",
    )
    engine.freeze()
    request = ModelEventEnvelope[object](
        payload={
            "intent": "routing_reducer",
            "payload": {
                "prompt": "Name the capital of France.",
                "task_type": "research",
                "correlation_id": str(correlation_id),
                "max_tokens": 32,
                "emitted_at": datetime.now(UTC).isoformat(),
                "tenant_id": tenant_id,
            },
            "excluded_backend_refs": [],
        },
        correlation_id=correlation_id,
        event_type="omnibase-infra.delegation-routing-request",
    )
    await bus.event_bus.publish(
        TOPIC_ID_ROUTING_REQUEST, None, request.model_dump_json().encode(), None
    )
    payload = await asyncio.wait_for(decision, timeout=30)
    assert isinstance(payload, dict)
    return payload["selected_model"]


async def test_routing_reads_tenant_served_models_live() -> None:
    bus = await Bus().start()
    await bus.session(T1, "edge-1", served_models=(OWN_MODEL,))
    assert await _selected_model(bus, T1) == OWN_MODEL


async def test_routing_reads_tenant_served_models_live_other_tenant_keeps_provider_model() -> (
    None
):
    bus = await Bus().start()
    await bus.session(T1, "edge-1", served_models=(OWN_MODEL,))
    assert await _selected_model(bus, T2) == PROVIDER_MODEL


async def test_routing_reads_tenant_served_models_live_ended_session_is_not_a_machine() -> (
    None
):
    bus = await Bus().start()
    await bus.session(T1, "edge-1", served_models=(OWN_MODEL,))
    await bus.session(T1, "edge-1", "TERMINATED", served_models=(OWN_MODEL,))
    assert await _selected_model(bus, T1) == PROVIDER_MODEL


async def test_routing_reads_tenant_served_models_live_no_reader_keeps_provider_model() -> (
    None
):
    bus = await Bus().start()
    await bus.session(T1, "edge-1", served_models=(OWN_MODEL,))
    assert await _selected_model(bus, T1, with_reader=False) == PROVIDER_MODEL
