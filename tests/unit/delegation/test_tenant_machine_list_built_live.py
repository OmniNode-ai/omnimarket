# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28105 AC1: the running delegation plugin builds the tenant machine model list itself.

The kernel registers ``PluginDelegation()`` with no list, so before this change every inference request was published
unaddressed. The plugin now reads the list from the gateway session events through the bus record reader the container
holds, and publishes a request for a model a tenant machine serves addressed to that machine.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.enums import EnumDispatchStatus
from omnibase_infra.models.dispatch.model_dispatch_result import ModelDispatchResult
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope
from omnibase_infra.runtime.event_bus_subcontract_wiring import (
    load_event_bus_subcontract,
    load_published_events_map,
)
from omnibase_infra.runtime.protocol_domain_plugin import ModelDomainPluginConfig

from omnimarket.handlers.plugin_bus_record_reader import PluginBusRecordReader
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_INFERENCE_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.plugin import (
    _CONTRACT_PATH,
    PluginDelegation,
    _build_delegation_result_applier,
)
from omnimarket.protocols.protocol_user_runtime_models import (
    ProtocolUserRuntimeModels,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1, T2
from tests.nodes.node_gateway_batch_pull_effect.fakes import Bus
from tests.nodes.node_gateway_batch_pull_effect.fakes import (
    plugin_config as reader_plugin_config,
)


def plugin_config(
    container: ModelONEXContainer, event_bus: object
) -> ModelDomainPluginConfig:
    """The config the kernel hands the delegation plugin (the omnibase_infra model)."""
    return ModelDomainPluginConfig(
        container=container,
        event_bus=event_bus,
        correlation_id=uuid4(),
        input_topic="unused",
        output_topic="unused",
        consumer_group="unused",
    )


async def _wired_container(bus: Bus) -> ModelONEXContainer:
    container = ModelONEXContainer()
    await PluginBusRecordReader().wire_handlers(
        reader_plugin_config(container, bus.event_bus)
    )
    return container


async def _published_destinations(
    bus: Bus, models: ProtocolUserRuntimeModels | None, model: str
) -> list[str | None]:
    subcontract = load_event_bus_subcontract(_CONTRACT_PATH)
    assert subcontract is not None
    applier = _build_delegation_result_applier(
        event_bus=bus.event_bus,
        output_topic=TOPIC_ID_INFERENCE_REQUEST,
        published_events_map=load_published_events_map(_CONTRACT_PATH),
        publish_topics=subcontract.publish_topics,
        user_runtimes=models,
    )
    cid = uuid4()
    intent = ModelInferenceIntent(
        base_url="http://127.0.0.1:1/v1/chat/completions",
        model=model,
        system_prompt="You are an assistant.",
        prompt="Summarize",
        max_tokens=64,
        correlation_id=cid,
    )
    result = ModelDispatchResult(
        status=EnumDispatchStatus.SUCCESS,
        topic="onex.evt.omnimarket.routing-decision.v1",
        started_at=datetime.now(UTC),
        correlation_id=cid,
        output_events=[intent],
    )
    with bind_dispatch_envelope(
        ModelEventEnvelope(
            envelope_id=uuid4(),
            payload={},
            correlation_id=cid,
            envelope_timestamp=datetime.now(UTC),
            tenant_id=T1,
        )
    ):
        await applier.apply(result, cid)
    held = await bus.event_bus.get_event_history(100, TOPIC_ID_INFERENCE_REQUEST)
    return [h.headers.destination for h in held]


@pytest.mark.unit
async def test_tenant_machine_list_built_live_from_session_events() -> None:
    bus = await Bus().start()
    await bus.session(T1, "edge-1", served_models=("my-local-model",))
    container = await _wired_container(bus)
    models = await PluginDelegation().tenant_runtime_models(
        plugin_config(container, bus.event_bus)
    )
    assert models is not None
    assert await models.runtime_for(T1, "my-local-model") == "edge-1"
    assert await models.runtime_for(T2, "my-local-model") is None
    assert await models.runtime_for(T1, "cloud-model") is None


@pytest.mark.unit
async def test_tenant_machine_list_built_live_addresses_the_request() -> None:
    bus = await Bus().start()
    await bus.session(T1, "edge-1", served_models=("my-local-model",))
    container = await _wired_container(bus)
    models = await PluginDelegation().tenant_runtime_models(
        plugin_config(container, bus.event_bus)
    )
    assert await _published_destinations(bus, models, "my-local-model") == ["edge-1"]


@pytest.mark.unit
async def test_tenant_machine_list_built_live_no_reader_is_none() -> None:
    bus = await Bus().start()
    models = await PluginDelegation().tenant_runtime_models(
        plugin_config(ModelONEXContainer(), bus.event_bus)
    )
    assert models is None


@pytest.mark.unit
async def test_tenant_machine_list_built_live_injected_list_wins() -> None:
    class _Injected:
        async def runtime_for(self, tenant_id: str | None, model: str) -> str | None:
            return "injected"

    bus = await Bus().start()
    injected = _Injected()
    models = await PluginDelegation(user_runtimes=injected).tenant_runtime_models(
        plugin_config(ModelONEXContainer(), bus.event_bus)
    )
    assert models is injected
