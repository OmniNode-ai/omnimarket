# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Six node contracts declare what runs them (OMN-27467).

Four of the six subscribe to no topic, so the event bus never starts them: node_overlay_store_load_effect and
node_delegation_check_probe_effect name the unit of the host installer registry whose timer runs a tick module of the
node, and node_agent_message_client_effect and node_agent_message_effect name the on_demand command a person or a lane
runs and the owner who answers for it. node_hook_install_emission_compute declares such a command too and subscribes
the command topic its runtime_dispatch names; node_tenant_provision_effect subscribes its provision topic and lists it
under externally_produced_topics with node_dev_identity_provision_effect as the producer, whose contract names the same
topic under tenant_provision_runtime. Each test reads the real contracts, and one runs the repository's trigger
declaration check over the six.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.handlers.handler_trigger_declaration_check import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models.model_trigger_declaration_check import (
    ModelTriggerCheckRequest,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
TOPIC = "onex.cmd.omnimarket.tenant-provision-requested.v1"
PRODUCER = "node_dev_identity_provision_effect"
HOST_UNIT_NODES: tuple[tuple[str, str, int], ...] = (
    ("node_overlay_store_load_effect", "overlay-store-load-systemd", 300),
    ("node_delegation_check_probe_effect", "delegation-check-probe", 3600),
)
ON_DEMAND_NODES: tuple[tuple[str, str], ...] = (
    ("node_agent_message_client_effect", ""),
    ("node_agent_message_effect", ""),
    (
        "node_hook_install_emission_compute",
        "onex.cmd.omnimarket.hook-install-emission-requested.v1",
    ),
)
SIX_NODES: tuple[str, ...] = (
    "node_overlay_store_load_effect",
    "node_delegation_check_probe_effect",
    "node_agent_message_client_effect",
    "node_agent_message_effect",
    "node_hook_install_emission_compute",
    "node_tenant_provision_effect",
)


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _contract(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / _contract_path(node)).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


@pytest.mark.parametrize(("node", "unit", "start_interval"), HOST_UNIT_NODES)
def test_the_host_unit_timer_runs_the_node(
    node: str, unit: str, start_interval: int
) -> None:
    host_unit = ModelRuntimeDispatchTriggers.model_validate(
        _contract(node)["runtime_dispatch"]
    ).host_unit
    assert host_unit is not None, f"{node} declares no runtime_dispatch.host_unit"
    assert host_unit.unit == unit
    units = load_units()
    assert host_unit.runs_node(units, node)
    declared = dict(units[unit])
    assert declared["platform"] == "systemd"
    assert dict(declared["schedule"])["start_interval"] == start_interval
    assert (ROOT / str(declared["entry_file"])).is_file()


@pytest.mark.parametrize(("node", "command_topic"), ON_DEMAND_NODES)
def test_the_on_demand_command_and_its_owner_are_declared(
    node: str, command_topic: str
) -> None:
    contract = _contract(node)
    on_demand = ModelRuntimeDispatchTriggers.model_validate(
        contract["runtime_dispatch"]
    ).on_demand
    assert on_demand is not None, f"{node} declares no runtime_dispatch.on_demand"
    assert on_demand.command.strip()
    assert on_demand.owner.strip()
    if command_topic:
        assert command_topic in contract["event_bus"]["subscribe_topics"]


def test_the_provision_topic_is_produced_by_the_dev_identity_provision_node() -> None:
    contract = _contract("node_tenant_provision_effect")
    assert TOPIC in contract["event_bus"]["subscribe_topics"]
    entries = [
        entry
        for entry in contract["externally_produced_topics"]
        if entry["topic"] == TOPIC
    ]
    assert entries, (
        f"node_tenant_provision_effect declares no externally_produced_topics entry for {TOPIC}"
    )
    assert any(PRODUCER in str(entry["producer"]) for entry in entries)
    assert _contract(PRODUCER)["tenant_provision_runtime"]["command_topic"] == TOPIC


def test_the_trigger_declaration_check_accepts_the_six_contracts() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(
            root=str(ROOT),
            contracts=tuple(_contract_path(node) for node in SIX_NODES),
        )
    )
    assert result.findings == ()
    assert result.needing_trigger == 4
