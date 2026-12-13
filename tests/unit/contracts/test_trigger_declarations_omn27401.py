# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The probe overlay example carries a regression_ticket section, and the beta board and probe have scheduled runners (OMN-27401)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.models.overlay_documents.model_delegation_check_probe_overlay import (
    ModelRegressionTicketSettings,
)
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
NODES = ROOT / "src" / "omnimarket" / "nodes"


def _load(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_probe_overlay_example_carries_a_regression_ticket_section() -> None:
    document = _load(
        NODES / "node_delegation_check_probe_effect" / "overlay.example.yaml"
    )
    assert "regression_ticket" in document
    settings = ModelRegressionTicketSettings.model_validate(
        document["regression_ticket"]
    )
    assert settings.state_file


def test_the_probe_runs_on_a_scheduled_host_unit() -> None:
    contract = _load(NODES / "node_delegation_check_probe_effect" / "contract.yaml")
    host_unit = ModelRuntimeDispatchTriggers.model_validate(
        contract["runtime_dispatch"]
    ).host_unit
    assert host_unit is not None
    assert host_unit.runs_node(load_units(), "node_delegation_check_probe_effect")


def test_the_beta_board_runs_as_a_step_of_the_scheduled_factory_floor_publish() -> None:
    contract = _load(NODES / "node_beta_board_effect" / "contract.yaml")
    callers = ModelRuntimeDispatchTriggers.model_validate(
        contract["runtime_dispatch"]
    ).callers
    assert [c.path for c in callers] == [
        "src/omnimarket/nodes/node_factory_floor_publish_effect/contract.yaml"
    ]
    publish = _load(NODES / "node_factory_floor_publish_effect" / "contract.yaml")
    steps = {s["name"]: s for s in publish["runtime"]["steps"]}
    assert steps["beta_board"]["module"] == "omnimarket.nodes.node_beta_board_effect"
    unit = load_units()["factory-floor-publish"]
    assert unit["schedule"]["start_interval"] == 300
    assert unit["module"] == "omnimarket.nodes.node_factory_floor_publish_effect"


@pytest.mark.parametrize(
    "node", ["node_launch_validity_compute", "node_cause_ticket_unresolved_effect"]
)
def test_a_request_topic_node_with_no_bus_producer_declares_its_on_demand_command(
    node: str,
) -> None:
    contract_path = f"src/omnimarket/nodes/{node}/contract.yaml"
    dispatch = _load(ROOT / contract_path)["runtime_dispatch"]
    on_demand = ModelRuntimeDispatchTriggers.model_validate(dispatch).on_demand
    assert on_demand is not None, f"{node} declares no runtime_dispatch.on_demand"
    assert node in on_demand.command
    assert on_demand.owner.strip()
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(contract_path,))
    )
    assert result.findings == ()
