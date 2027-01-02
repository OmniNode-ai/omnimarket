# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC5 of OMN-28703 for a person whose only model is their own: the refused task says that the computer was away.

Real here: the routing handler with its directory of computers, the refusal, and the boundary that turns the
refusal into the words of the receipt. The account has no provider key in the cloud.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_infra.runtime.boundary_failure_terminal import classify_boundary_failure
from omnibase_infra.utils.util_error_sanitization import sanitize_error_message

from omnimarket.handlers.plugin_bus_record_reader import PluginBusRecordReader
from omnimarket.handlers.routing.customer_key_terminus import CustomerKeyRefusedError
from omnimarket.handlers.tenant_runtime_models import TenantRuntimeModels
from omnimarket.models.model_tenant_machine_model import OWN_MACHINE_AWAY_MARKER
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_ROUTING_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer import routing_intent_decider
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_routing_intent import (
    HandlerRoutingIntent,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1
from tests.nodes.node_gateway_batch_pull_effect.fakes import Bus, plugin_config

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]
_COMPUTER = "onex-1111111111111111"


async def _reason(monkeypatch: pytest.MonkeyPatch, *events: str) -> str:
    """What the receipt gives as the reason, after these session events of the computer."""
    db = InmemoryDatabaseAdapter()  # no provider row, so no key
    monkeypatch.setattr(routing_intent_decider, "resolve_tenant_overlay_db", lambda: db)
    bus = await Bus().start()
    for event in events:
        await bus.session(T1, _COMPUTER, event, served_models=("m",))
    container = ModelONEXContainer()
    await PluginBusRecordReader().wire_handlers(plugin_config(container, bus.event_bus))
    correlation_id = uuid4()
    request = ModelDelegationRequest(
        prompt="Name the capital of France.",
        task_type="research",
        correlation_id=correlation_id,
        max_tokens=32,
        emitted_at=datetime.now(UTC),
        tenant_id=T1,
    )
    with pytest.raises(CustomerKeyRefusedError) as refused:
        await HandlerRoutingIntent(container).handle(
            ModelRoutingIntent(payload=request)
        )
    ended = classify_boundary_failure(
        refused.value,
        topic=TOPIC_ID_ROUTING_REQUEST,
        correlation_id=correlation_id,
        failure_reason=sanitize_error_message(refused.value),
    )
    return ended.failure_reason


async def test_onex_connect_away_says_so_to_a_person_without_a_provider_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """onex makes its sentence of what stands behind the marker."""
    said = await _reason(monkeypatch, "ATTACHED", "DETACHED")
    assert OWN_MACHINE_AWAY_MARKER in said, said
    assert "own-machine" not in said, "an older onex would hide the missing key"
    assert "provider key" in said.lower(), said


async def test_onex_connect_away_says_so_only_when_a_computer_was_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Somebody who never connected a computer still reads what is missing: a provider key."""
    said = await _reason(monkeypatch)
    assert OWN_MACHINE_AWAY_MARKER not in said, said
    assert "provider key" in said.lower(), said


async def test_onex_connect_away_says_so_not_in_place_of_the_missing_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whether a computer was away cannot be read: the refusal goes out as it is."""

    async def _broken(self: object, tenant_id: str | None) -> str | None:
        raise OSError("the session topic cannot be read")

    monkeypatch.setattr(TenantRuntimeModels, "away_machine", _broken)
    said = await _reason(monkeypatch, "ATTACHED", "DETACHED")
    assert "provider key" in said.lower(), said
    assert OWN_MACHINE_AWAY_MARKER not in said, said
