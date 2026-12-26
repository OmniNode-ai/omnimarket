# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cost summary node declares no table it does not write (OMN-18975).

The handler has no database write, yet the contract declared a write on
``llm_cost_aggregates``. That declaration put the node on the runtime's
projection arm, so it consumed events and wrote zero rows. These tests read the
real contract and dispatch through the wiring the runtime builds for it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.services.service_handler_resolver import ServiceHandlerResolver
from omnibase_core.services.service_local_handler_ownership_query import (
    ServiceLocalHandlerOwnershipQuery,
)
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import _prepare_handler_wiring
from omnibase_infra.runtime.event_bus_subcontract_wiring import (
    load_published_events_map,
)
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine
from omnibase_infra.topology import load_topology_profile

from omnimarket.nodes.node_projection_cost_summary.handlers.handler_projection_cost_summary import (
    HandlerProjectionCostSummary,
)
from omnimarket.nodes.node_projection_cost_summary.models import (
    ModelCostSummaryProjectionEvent,
)

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_projection_cost_summary/contract.yaml"
)


def test_contract_declares_no_database_table() -> None:
    manifest = discover_contracts_from_paths([_CONTRACT])
    assert not manifest.errors, manifest.errors
    db_io = manifest.contracts[0].db_io
    assert db_io is None or not db_io.db_tables


def test_event_without_a_time_gets_no_invented_minute() -> None:
    snapshot = HandlerProjectionCostSummary().handle(
        ModelCostSummaryProjectionEvent.model_validate({"cost_usd": 0.5})
    )
    assert snapshot.snapshot_timestamp_minute is None


@pytest.mark.asyncio
async def test_runtime_wiring_hands_the_typed_event_and_returns_the_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Never connected to: the projection arm refuses to build without a DSN, so
    # this lets the merge base fail on the assertion and not on the environment.
    for name in ("OMNIDASH_ANALYTICS_DB_URL", "ONEX_TENANT_DB_URL"):
        monkeypatch.setenv(name, "postgresql://probe:probe@127.0.0.1:1/probe")
    contract = discover_contracts_from_paths([_CONTRACT]).contracts[0]
    assert contract.handler_routing is not None
    event_bus = EventBusInmemory()
    prepared = _prepare_handler_wiring(
        contract=contract,
        entry=contract.handler_routing.handlers[0],
        dispatch_engine=MessageDispatchEngine(),
        resolver=ServiceHandlerResolver(),
        ownership_query=ServiceLocalHandlerOwnershipQuery(
            local_node_names=frozenset({contract.name})
        ),
        event_bus=event_bus,
        container=ModelONEXContainer(),
        topology=load_topology_profile("local"),
    )
    assert prepared.dispatcher is not None

    result = await prepared.dispatcher(
        ModelEventEnvelope(
            payload={
                "model_id": "local-model",
                "cost_usd": 1.25,
                "timestamp": "2026-04-29T12:34:56Z",
            }
        )
    )

    assert result is not None
    assert [
        (type(event).__name__, event.model_dump()) for event in result.output_events
    ] == [
        (
            "ModelCostSummarySnapshot",
            {
                "snapshot_type": "cost_summary",
                "window": "latest",
                "snapshot_timestamp_minute": "2026-04-29T12:34:00+00:00",
                "total_estimated_cost_usd": "1.25",
                "total_savings_usd": "0",
                "source_event_count": 1,
            },
        )
    ]
    assert load_published_events_map(contract.contract_path) == {
        "ModelCostSummarySnapshot": "onex.evt.omnimarket.cost-summary-snapshot.v1"
    }
