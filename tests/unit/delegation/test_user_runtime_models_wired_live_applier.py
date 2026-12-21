# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The result applier the plugin builds (the live path) addresses a request to the tenant machine that serves its model."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.enums import EnumDispatchStatus
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.models.dispatch.model_dispatch_result import ModelDispatchResult
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope
from omnibase_infra.runtime.event_bus_subcontract_wiring import (
    load_event_bus_subcontract,
    load_published_events_map,
)

from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_INFERENCE_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.plugin import (
    _CONTRACT_PATH,
    _build_delegation_result_applier,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.runtime_models import (
    TenantRuntimeModels,
)


class _Directory:
    """A machine directory: the (tenant, machine) pairs held, each with the models its session event listed."""

    def __init__(self, held: dict[tuple[str, str], frozenset[str]]) -> None:
        self._held = held

    async def runtimes_for(self, tenant_id: str) -> frozenset[str]:
        return frozenset(r for (t, r) in self._held if t == tenant_id)

    async def models_for(self, tenant_id: str, runtime_id: str) -> frozenset[str]:
        return self._held.get((tenant_id, runtime_id), frozenset())


def _models() -> TenantRuntimeModels:
    return TenantRuntimeModels(
        _Directory({("tenant-a", "machine-2"): frozenset({"my-local-model"})})
    )


@contextmanager
def _consumed(tenant_id: str | None) -> Iterator[None]:
    with bind_dispatch_envelope(
        ModelEventEnvelope(
            envelope_id=uuid4(),
            payload={},
            correlation_id=uuid4(),
            envelope_timestamp=datetime.now(UTC),
            tenant_id=tenant_id,
        )
    ):
        yield


async def _publish(
    model: str, *, tenant_id: str | None, inject: bool
) -> list[str | None]:
    bus = EventBusInmemory(environment="test", group="test")
    await bus.start()
    subcontract = load_event_bus_subcontract(_CONTRACT_PATH)
    assert subcontract is not None
    applier = _build_delegation_result_applier(
        event_bus=bus,
        output_topic=TOPIC_ID_INFERENCE_REQUEST,
        published_events_map=load_published_events_map(_CONTRACT_PATH),
        publish_topics=subcontract.publish_topics,
        **({"user_runtimes": _models()} if inject else {}),
    )
    cid = uuid4()
    intent = ModelInferenceIntent(
        base_url="http://127.0.0.1:1/v1/chat/completions",
        model=model,
        system_prompt="You are an assistant.",
        prompt="Write tests",
        max_tokens=1024,
        correlation_id=cid,
    )
    result = ModelDispatchResult(
        status=EnumDispatchStatus.SUCCESS,
        topic="onex.evt.omnimarket.routing-decision.v1",
        started_at=datetime.now(UTC),
        correlation_id=cid,
        output_events=[intent],
    )
    with _consumed(tenant_id) if tenant_id is not None else nullcontext():
        await applier.apply(result, cid)
    held = await bus.get_event_history(100, TOPIC_ID_INFERENCE_REQUEST)
    return [h.headers.destination for h in held]


@pytest.mark.unit
async def test_user_runtime_models_wired_live_applier_addresses_model_on_tenant_machine() -> (
    None
):
    assert await _publish("my-local-model", tenant_id="tenant-a", inject=True) == [
        "machine-2"
    ]


@pytest.mark.unit
async def test_user_runtime_models_wired_live_applier_model_on_no_machine_is_unaddressed() -> (
    None
):
    assert await _publish("cloud-model", tenant_id="tenant-a", inject=True) == [None]


@pytest.mark.unit
async def test_user_runtime_models_wired_live_applier_no_list_injected_is_unaddressed() -> (
    None
):
    assert await _publish("my-local-model", tenant_id="tenant-a", inject=False) == [
        None
    ]


@pytest.mark.unit
async def test_user_runtime_models_wired_live_applier_no_tenant_is_unaddressed() -> (
    None
):
    assert await _publish("my-local-model", tenant_id=None, inject=True) == [None]
