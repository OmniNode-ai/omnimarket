# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Nine nodes of the awaiting reply, board truth and delegation acceptance group declare the trigger that runs them (OMN-26867).

Each contract declared none of the typed keys the trigger declaration check reads, so the check refused each of them.
Three nodes have no caller and stay refused as listed dead candidates. Each test runs the repository's own check over
the real contract file.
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

DECLARED_NODES = [
    "node_awaiting_reply_compute",
    "node_awaiting_reply_effect",
    "node_board_truth_compute",
    "node_delegation_acceptance_judge_compute",
    "node_delegation_acceptance_judged_publish_effect",
    "node_delegation_eval_orchestrator",
    "node_delegation_output_extract_compute",
    "node_golden_chain_generator_compute",
    "node_golden_chain_sweep",
]

REFUSED_NODES = [
    "node_board_truth_reconcile_effect",
    "node_delegation_eval_sample_compute",
    "node_delegation_output_materialize_effect",
]


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _dispatch(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / _contract_path(node)).read_text("utf-8"))
    return dict(loaded["runtime_dispatch"])


@pytest.mark.parametrize("node", DECLARED_NODES)
def test_the_contract_declares_a_caller_or_an_on_demand_command_with_an_owner(
    node: str,
) -> None:
    triggers = ModelRuntimeDispatchTriggers.model_validate(_dispatch(node))
    if triggers.on_demand is not None:
        assert triggers.on_demand.command.strip()
        assert triggers.on_demand.owner.strip()
    else:
        assert triggers.callers, f"{node} declares neither on_demand nor callers"
        for caller in triggers.callers:
            assert (ROOT / caller.path).is_file()


@pytest.mark.parametrize("node", DECLARED_NODES)
def test_the_trigger_declaration_check_finds_no_missing_trigger(
    node: str,
) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(_contract_path(node),))
    )
    assert result.needing_trigger == 1
    assert result.findings == (), (
        f"{node} still has trigger declaration findings: {result.findings}"
    )


@pytest.mark.parametrize("node", REFUSED_NODES)
def test_refused_nodes_stay_visible_as_no_trigger_declared(
    node: str,
) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(_contract_path(node),))
    )
    assert len(result.findings) == 1, (
        f"{node} expected exactly one finding but got {len(result.findings)}"
    )
    assert result.findings[0].reason == "no-trigger-declared", (
        f"{node} expected reason 'no-trigger-declared' but got '{result.findings[0].reason}'"
    )


@pytest.mark.parametrize("node", REFUSED_NODES)
def test_a_dead_candidate_stays_refused_until_something_runs_it(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(_contract_path(node),))
    )
    assert len(result.findings) == 1
