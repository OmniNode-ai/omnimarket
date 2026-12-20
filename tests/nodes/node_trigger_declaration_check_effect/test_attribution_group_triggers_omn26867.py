# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Attribution group triggers are declared in contracts and checked against the repository.

Six of the nine nodes of the attribution, eval and routing group name what runs them: three an on-demand command with its
owner, three a caller file. The other three are dead candidates: nothing starts them and their contracts declare nothing, so
the check still refuses them, and a retirement is a separate decision.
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
NODE_EXPERIMENT_RESULT_RECORD_COMPUTE = "node_experiment_result_record_compute"
NODE_CODE_EVAL_SUITE_CENSUS_COMPUTE = "node_code_eval_suite_census_compute"
NODE_PROVIDER_MODEL_CATALOGUE_EFFECT = "node_provider_model_catalogue_effect"
NODE_DELEGATION_ROUTING_REDUCER = "node_delegation_routing_reducer"
NODE_HOUSE_ROUTING_OVERLAY_EFFECT = "node_house_routing_overlay_effect"
NODE_CODE_CONTRACT_SCORE_EFFECT = "node_code_contract_score_effect"
NODE_EXECUTION_ATTRIBUTION_COMPUTE = "node_execution_attribution_compute"
NODE_MERGE_ATTRIBUTION_COMPUTE = "node_merge_attribution_compute"
NODE_EVIDENCE_COLLECTOR_EFFECT = "node_evidence_collector_effect"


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
        NODE_EXPERIMENT_RESULT_RECORD_COMPUTE,
        NODE_CODE_EVAL_SUITE_CENSUS_COMPUTE,
        NODE_PROVIDER_MODEL_CATALOGUE_EFFECT,
        NODE_DELEGATION_ROUTING_REDUCER,
        NODE_HOUSE_ROUTING_OVERLAY_EFFECT,
        NODE_CODE_CONTRACT_SCORE_EFFECT,
    ],
)
def test_each_node_that_needs_a_trigger_declares_one(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(_contract_path(node),))
    )
    assert result.needing_trigger == 1
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []


@pytest.mark.parametrize(
    "node",
    [
        NODE_EXPERIMENT_RESULT_RECORD_COMPUTE,
        NODE_CODE_EVAL_SUITE_CENSUS_COMPUTE,
        NODE_HOUSE_ROUTING_OVERLAY_EFFECT,
    ],
)
def test_on_demand_declarations_name_command_and_owner(node: str) -> None:
    on_demand = _triggers(node).on_demand
    assert on_demand is not None
    assert on_demand.command.strip()
    assert on_demand.owner.strip()


def test_caller_nodes_declare_exact_callers() -> None:
    provider_triggers = _triggers(NODE_PROVIDER_MODEL_CATALOGUE_EFFECT)
    assert [caller.path for caller in provider_triggers.callers] == [
        ".github/workflows/routing-tier-bindability.yml"
    ]

    delegation_triggers = _triggers(NODE_DELEGATION_ROUTING_REDUCER)
    assert [caller.path for caller in delegation_triggers.callers] == [
        "src/omnimarket/nodes/node_delegation_orchestrator/handlers/handler_delegation_workflow.py"
    ]

    contract_triggers = _triggers(NODE_CODE_CONTRACT_SCORE_EFFECT)
    assert [caller.path for caller in contract_triggers.callers] == [
        "src/omnimarket/nodes/node_code_eval_trial_orchestrator/orchestration/contract_config.py"
    ]


@pytest.mark.parametrize(
    "node",
    [
        NODE_EXECUTION_ATTRIBUTION_COMPUTE,
        NODE_MERGE_ATTRIBUTION_COMPUTE,
        NODE_EVIDENCE_COLLECTOR_EFFECT,
    ],
)
def test_dead_candidates_still_produce_expected_findings(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(_contract_path(node),))
    )
    assert len(result.findings) == 1
    assert result.findings[0].node == node
    assert result.findings[0].reason == EnumTriggerFindingReason.NO_TRIGGER_DECLARED
