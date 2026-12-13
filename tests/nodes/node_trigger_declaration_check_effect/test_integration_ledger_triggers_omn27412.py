# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each node the integration ledger read NOT RUNNING for lack of a trigger names what runs it, in its contract.

The nodes below are the ones touched by seven merged changes (landing downstream check, ledger bus readers, dev identity
provision, census group 2 and 3 readers, delegation check probe). Each is started by a command, a caller file or a host
unit rather than a produced bus topic; the contract of each names that trigger, and the node trigger declaration check
accepts it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.nodes.node_trigger_declaration_check_effect.handlers import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
    ModelTriggerCheckRequest,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
NODES = (
    "node_landing_downstream_check_effect",
    "node_idle_slot_fill_effect",
    "node_operator_capture_effect",
    "node_dev_identity_provision_effect",
    "node_work_ledger_reader_effect",
    "node_merged_running_count_effect",
    "node_plans_today_effect",
    "node_ilo_redfish_effect",
    "node_delegation_check_probe_effect",
)
ON_DEMAND_ADDED = ("node_plans_today_effect", "node_ilo_redfish_effect")


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


@pytest.mark.parametrize("node", NODES)
def test_node_declares_the_trigger_that_runs_it(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(_contract_path(node),))
    )
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []


@pytest.mark.parametrize("node", ON_DEMAND_ADDED)
def test_on_demand_trigger_names_a_command_that_runs_this_node(node: str) -> None:
    contract: dict[str, Any] = yaml.safe_load(
        (REPO_ROOT / _contract_path(node)).read_text(encoding="utf-8")
    )
    on_demand = ModelRuntimeDispatchTriggers.model_validate(
        contract["runtime_dispatch"]
    ).on_demand
    assert on_demand is not None
    assert f"omnimarket.nodes.{node}" in on_demand.command
    assert on_demand.owner.strip()
