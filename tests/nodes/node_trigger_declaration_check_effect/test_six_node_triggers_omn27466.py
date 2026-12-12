# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each of six merged nodes names what runs it, in its contract, checked against the repository.

The six nodes read NOT RUNNING on the dev runtime because none of them is started by a bus topic that something
produces: a host timer unit, a caller file or an on-demand command runs each one. The contract of each names that
trigger. These tests hold the names to the host installer's unit table and to the files of this repository, so a
renamed unit or a removed caller turns a test red, and they run the node trigger declaration check on each contract.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import (
    ModelHostUnitTrigger,
    ModelRuntimeDispatchTriggers,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.handlers import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
    EnumTriggerFindingReason,
    ModelTriggerCheckRequest,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
FRICTION = "node_friction_rollup_tick_effect"
PROBE = "node_delegation_check_probe_effect"
BETA_BOARD = "node_beta_board_effect"
FLOOR_COMPUTE = "node_factory_floor_compute"
HOST_TABLE = "node_host_table_keys_read_effect"
CROSS_OWNER = "node_cross_owner_ask_check_compute"
PUBLISH_CONTRACT = (
    "src/omnimarket/nodes/node_factory_floor_publish_effect/contract.yaml"
)


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _triggers(node: str) -> ModelRuntimeDispatchTriggers:
    contract: dict[str, Any] = yaml.safe_load(
        (REPO_ROOT / _contract_path(node)).read_text(encoding="utf-8")
    )
    return ModelRuntimeDispatchTriggers.model_validate(contract["runtime_dispatch"])


@pytest.mark.parametrize(
    "node", [PROBE, BETA_BOARD, FLOOR_COMPUTE, HOST_TABLE, CROSS_OWNER]
)
def test_each_node_that_needs_a_trigger_declares_one(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(_contract_path(node),))
    )
    assert result.needing_trigger == 1
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []


@pytest.mark.parametrize(
    ("node", "unit"),
    [(FRICTION, "friction-rollup"), (PROBE, "delegation-check-probe")],
)
def test_host_unit_declarations_run_the_node(node: str, unit: str) -> None:
    host_unit = _triggers(node).host_unit
    assert host_unit is not None
    assert host_unit.unit == unit
    assert host_unit.runs_node(load_units(), node) is True


def test_beta_board_runs_as_a_step_of_a_scheduled_unit() -> None:
    callers = [caller.path for caller in _triggers(BETA_BOARD).callers]
    assert callers == [PUBLISH_CONTRACT]
    publish = (REPO_ROOT / PUBLISH_CONTRACT).read_text(encoding="utf-8")
    assert f"module: omnimarket.nodes.{BETA_BOARD}" in publish
    unit = load_units()["factory-floor-publish"]
    assert unit["schedule"]
    assert unit["module"] == "omnimarket.nodes.node_factory_floor_publish_effect"


@pytest.mark.parametrize("node", [HOST_TABLE, CROSS_OWNER])
def test_on_demand_declarations_name_command_and_owner(node: str) -> None:
    on_demand = _triggers(node).on_demand
    assert on_demand is not None
    assert on_demand.command.strip()
    assert on_demand.owner.strip()


def test_a_host_unit_that_does_not_exist_is_refused() -> None:
    assert (
        ModelHostUnitTrigger(unit="no-such-unit").runs_node(load_units(), FRICTION)
        is False
    )


def test_a_contract_that_names_nothing_is_refused(tmp_path: Path) -> None:
    node = "node_nothing_runs_me"
    contract = tmp_path / "src" / "omnimarket" / "nodes" / node / "contract.yaml"
    contract.parent.mkdir(parents=True)
    contract.write_text(
        f"name: {node}\nevent_bus:\n  subscribe_topics: []\n", encoding="utf-8"
    )
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(tmp_path), contracts=(_contract_path(node),))
    )
    assert [(f.node, f.reason) for f in result.findings] == [
        (node, EnumTriggerFindingReason.NO_TRIGGER_DECLARED)
    ]
