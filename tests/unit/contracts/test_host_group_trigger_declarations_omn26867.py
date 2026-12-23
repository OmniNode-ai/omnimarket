# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Trigger declarations for the host-group nodes (OMN-26867).

Each test reads the real files of the node.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.nodes.node_trigger_declaration_check_effect.handlers.handler_trigger_declaration_check import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models.model_trigger_declaration_check import (
    ModelTriggerCheckRequest,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
CONTRACT = "src/omnimarket/nodes/{node}/contract.yaml"

CALLERS_PATH = (
    "src/omnimarket/nodes/node_host_drift_plugin_revision_orchestrator"
    "/handlers/handler_plugin_revision_check.py"
)
BRANCH_DEPLOY_CALLERS_PATH = (
    "src/omnimarket/nodes/node_branch_deploy_orchestrator/contract.yaml"
)


def _contract(node: str) -> dict[str, Any]:
    contract_path = CONTRACT.format(node=node)
    loaded = yaml.safe_load((ROOT / contract_path).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


@pytest.mark.parametrize(
    "node",
    [
        "node_host_drift_plugin_revision_compute",
        "node_host_drift_plugin_rules_effect",
    ],
)
def test_caller_nodes_point_to_handler_plugin_revision_check(node: str) -> None:
    dispatch = _contract(node)["runtime_dispatch"]
    callers = ModelRuntimeDispatchTriggers.model_validate(dispatch).callers
    assert [caller.path for caller in callers] == [CALLERS_PATH], node


@pytest.mark.parametrize(
    "node",
    [
        "node_branch_deploy_command_effect",
        "node_branch_deploy_probe_effect",
        "node_branch_deploy_slot_effect",
    ],
)
def test_branch_deploy_nodes_point_to_orchestrator_contract(node: str) -> None:
    dispatch = _contract(node)["runtime_dispatch"]
    callers = ModelRuntimeDispatchTriggers.model_validate(dispatch).callers
    assert [caller.path for caller in callers] == [BRANCH_DEPLOY_CALLERS_PATH], node


def test_install_request_node_declares_on_demand_with_owner_and_command() -> None:
    node = "node_install_request_effect"
    dispatch = _contract(node)["runtime_dispatch"]
    on_demand = ModelRuntimeDispatchTriggers.model_validate(dispatch).on_demand
    assert on_demand is not None, f"{node} declares no runtime_dispatch.on_demand"
    assert on_demand.owner.strip()
    assert node in on_demand.command


@pytest.mark.parametrize(
    "node",
    [
        "node_host_drift_plugin_revision_compute",
        "node_host_drift_plugin_rules_effect",
        "node_branch_deploy_command_effect",
        "node_branch_deploy_probe_effect",
        "node_branch_deploy_slot_effect",
        "node_install_request_effect",
    ],
)
def test_trigger_declaration_check_finds_the_declaration(node: str) -> None:
    contract_path = CONTRACT.format(node=node)
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(contract_path,))
    )
    assert result.findings == ()


@pytest.mark.parametrize(
    "node",
    [
        "node_automation_liveness_deadman_effect",
        "node_automation_liveness_watchdog_compute",
        "node_automation_liveness_watchdog_effect",
        "node_host_drift_plugin_install_judge_compute",
        "node_host_drift_plugin_revision_orchestrator",
        "node_host_drift_plugin_sync_effect",
    ],
)
def test_dead_candidates_are_refused_with_no_trigger_declared(node: str) -> None:
    contract_path = CONTRACT.format(node=node)
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(contract_path,))
    )
    assert len(result.findings) > 0, (
        f"{node} unexpectedly passed the trigger declaration check"
    )
    assert any(
        "no-trigger-declared" in str(finding.reason) for finding in result.findings
    )
