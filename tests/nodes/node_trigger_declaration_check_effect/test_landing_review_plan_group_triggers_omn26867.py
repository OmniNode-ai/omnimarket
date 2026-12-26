# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each of eight merged nodes names a caller file, in its contract, checked against the repository.

The eight nodes read NOT RUNNING on the dev runtime because none of them is started by a bus topic that something
produces: a caller file runs each one. The contract of each names that trigger. These tests hold the names to the
files of this repository, so a renamed caller turns a test red, and they run the node trigger declaration check on
each contract.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import (
    ModelRuntimeDispatchTriggers,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.handlers import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
    ModelTriggerCheckRequest,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]

PR_LANDING_DECISION_COMPUTE = "node_pr_landing_decision_compute"
PR_LANDING_TICK_COMPUTE = "node_pr_landing_tick_compute"
PR_LANDING_LIVENESS_READ_EFFECT = "node_pr_landing_liveness_read_effect"
REVIEW_GATE_CONTEXT_COMPUTE = "node_review_gate_context_compute"
REVIEW_GATE_CONTEXT_EFFECT = "node_review_gate_context_effect"
AGENT_REVIEW_HARNESS_RUNG_EFFECT = "node_agent_review_harness_rung_effect"
SCHEDULE_VERDICT_COMPUTE = "node_schedule_verdict_compute"
OPEN_WORK_ROLL_COMPUTE = "node_open_work_roll_compute"
INSTALL_CANARY_EFFECT = "node_install_canary_effect"

CALLER_NODES: list[str] = [
    PR_LANDING_DECISION_COMPUTE,
    PR_LANDING_TICK_COMPUTE,
    PR_LANDING_LIVENESS_READ_EFFECT,
    REVIEW_GATE_CONTEXT_COMPUTE,
    REVIEW_GATE_CONTEXT_EFFECT,
    AGENT_REVIEW_HARNESS_RUNG_EFFECT,
    SCHEDULE_VERDICT_COMPUTE,
    OPEN_WORK_ROLL_COMPUTE,
]

DECLARED_NODES: list[str] = [*CALLER_NODES, INSTALL_CANARY_EFFECT]

CALLER_PATHS: dict[str, str] = {
    PR_LANDING_DECISION_COMPUTE: (
        "src/omnimarket/nodes/node_pr_landing_tick_compute/"
        "handlers/handler_pr_landing_tick.py"
    ),
    PR_LANDING_TICK_COMPUTE: (
        "src/omnimarket/nodes/node_pr_landing_tick_orchestrator/handlers/tick_ports.py"
    ),
    PR_LANDING_LIVENESS_READ_EFFECT: (
        "src/omnimarket/nodes/node_pr_landing_tick_orchestrator/"
        "handlers/tick_liveness.py"
    ),
    REVIEW_GATE_CONTEXT_COMPUTE: (
        "src/omnimarket/nodes/node_review_gate_context_orchestrator/"
        "runtime_review_gate_context_sweep.py"
    ),
    REVIEW_GATE_CONTEXT_EFFECT: (
        "src/omnimarket/nodes/node_review_gate_context_orchestrator/"
        "runtime_review_gate_context_sweep.py"
    ),
    AGENT_REVIEW_HARNESS_RUNG_EFFECT: (
        "src/omnimarket/nodes/node_agent_review_dispatch_orchestrator/"
        "adapters/adapter_agent_review_ports.py"
    ),
    SCHEDULE_VERDICT_COMPUTE: (
        "src/omnimarket/nodes/node_schedule_verdict_effect/"
        "handlers/handler_schedule_verdict_scheduled.py"
    ),
    OPEN_WORK_ROLL_COMPUTE: (
        "src/omnimarket/nodes/node_item_owner_dispatch_effect/runtime_open_work_roll.py"
    ),
}


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _triggers(node: str) -> ModelRuntimeDispatchTriggers:
    contract: dict[str, Any] = yaml.safe_load(
        (REPO_ROOT / _contract_path(node)).read_text(encoding="utf-8")
    )
    return ModelRuntimeDispatchTriggers.model_validate(contract["runtime_dispatch"])


@pytest.mark.parametrize("node", DECLARED_NODES)
def test_each_node_that_needs_a_trigger_declares_one(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(_contract_path(node),))
    )
    assert result.needing_trigger == 1
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []


@pytest.mark.parametrize("node", CALLER_NODES)
def test_caller_path_list_matches_and_file_names_node(node: str) -> None:
    callers = [caller.path for caller in _triggers(node).callers]
    assert callers == [CALLER_PATHS[node]]
    file_text = (REPO_ROOT / CALLER_PATHS[node]).read_text(encoding="utf-8")
    assert node in file_text


def test_on_demand_declarations_name_command_and_owner() -> None:
    on_demand = _triggers(INSTALL_CANARY_EFFECT).on_demand
    assert on_demand is not None
    assert on_demand.command.strip()
    assert on_demand.owner.strip()
