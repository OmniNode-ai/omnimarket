# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Trigger declarations for seven nodes are checked against their contracts and the repository.

The seven nodes read NOT RUNNING on the dev runtime because none of them is started by a bus topic that something
produces: a caller file or an on-demand command runs each one. The contract of each names that trigger. These tests
hold the names to the files of this repository, so a removed caller turns a test red, and they run the node trigger
declaration check on each contract.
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
    EnumTriggerFindingReason,
    ModelTriggerCheckRequest,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
LANE_CONTAINER_BUDGET_COMPUTE = "node_lane_container_budget_compute"
FLOOR_SIMPLE_COMPUTE = "node_floor_simple_compute"
WORK_STATE_PROJECTION_COMPUTE = "node_work_state_projection_compute"
CI_RED_KIND_RULE_COMPUTE = "node_ci_red_kind_rule_compute"
RULING_REGISTER_COMPUTE = "node_ruling_register_compute"
AB_COMPARE_ORCHESTRATOR = "node_ab_compare_orchestrator"
GPU_POWER_CAPS_EFFECT = "node_gpu_power_caps_effect"
AUTOMATION_LIVENESS_DEADMAN_COMPUTE = "node_automation_liveness_deadman_compute"


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _triggers(node: str) -> ModelRuntimeDispatchTriggers:
    contract: dict[str, Any] = yaml.safe_load(
        (REPO_ROOT / _contract_path(node)).read_text(encoding="utf-8")
    )
    return ModelRuntimeDispatchTriggers.model_validate(contract["runtime_dispatch"])


@pytest.mark.parametrize(
    "node",
    [
        LANE_CONTAINER_BUDGET_COMPUTE,
        FLOOR_SIMPLE_COMPUTE,
        WORK_STATE_PROJECTION_COMPUTE,
        CI_RED_KIND_RULE_COMPUTE,
        RULING_REGISTER_COMPUTE,
        AB_COMPARE_ORCHESTRATOR,
        GPU_POWER_CAPS_EFFECT,
    ],
)
def test_each_node_that_needs_a_trigger_declares_one(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(_contract_path(node),))
    )
    assert result.needing_trigger == 1
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []


@pytest.mark.parametrize(
    ("node", "caller_path"),
    [
        (
            LANE_CONTAINER_BUDGET_COMPUTE,
            "src/omnimarket/nodes/node_factory_floor_effect/source_loader.py",
        ),
        (
            FLOOR_SIMPLE_COMPUTE,
            "src/omnimarket/nodes/node_floor_simple_effect/handlers/handler_floor_simple_tick.py",
        ),
        (
            WORK_STATE_PROJECTION_COMPUTE,
            "src/omnimarket/nodes/node_work_state_projection_effect/runtime_work_state.py",
        ),
        (
            CI_RED_KIND_RULE_COMPUTE,
            "src/omnimarket/nodes/node_lane_work_event_classify_compute/handlers/handler_lane_work_event_classify.py",
        ),
        (
            RULING_REGISTER_COMPUTE,
            "src/omnimarket/nodes/node_ruling_register_effect/runtime_ruling_register.py",
        ),
        (AB_COMPARE_ORCHESTRATOR, "src/omnimarket/cli/cli_ab_compare.py"),
    ],
)
def test_caller_declarations_name_the_file(node: str, caller_path: str) -> None:
    callers = [caller.path for caller in _triggers(node).callers]
    assert callers == [caller_path]


def test_gpu_node_declares_on_demand_with_command_and_owner() -> None:
    on_demand = _triggers(GPU_POWER_CAPS_EFFECT).on_demand
    assert on_demand is not None
    assert on_demand.command.strip()
    assert on_demand.owner.strip()


def test_deadman_compute_node_declares_no_trigger() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(
            root=str(REPO_ROOT),
            contracts=(_contract_path(AUTOMATION_LIVENESS_DEADMAN_COMPUTE),),
        )
    )
    assert [(f.node, f.reason) for f in result.findings] == [
        (
            AUTOMATION_LIVENESS_DEADMAN_COMPUTE,
            EnumTriggerFindingReason.NO_TRIGGER_DECLARED,
        )
    ]
