# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merge sweep, hand-off and pull request lifecycle nodes name what runs them."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_trigger_declaration_check_effect.handlers import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
    ModelTriggerCheckRequest,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]

NODES = [
    "node_merge_sweep_auto_merge_arm_effect",
    "node_merge_sweep_compute",
    "node_merge_sweep_effect",
    "node_merge_sweep_reading_compute",
    "node_pr_handoff_decision_compute",
    "node_pr_handoff_ledger_effect",
    "node_pr_lifecycle_fix_effect",
    "node_pr_lifecycle_merge_effect",
]


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


@pytest.mark.parametrize("node", NODES)
def test_merge_handoff_lifecycle_nodes_declare_trigger(node: str) -> None:
    contract = _contract_path(node)
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(contract,))
    )
    assert result.needing_trigger == 1
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []


@pytest.mark.parametrize("node", NODES)
def test_merge_handoff_lifecycle_nodes_have_valid_callers(node: str) -> None:
    contract_rel = _contract_path(node)
    contract_abs = REPO_ROOT / contract_rel
    data = yaml.safe_load(contract_abs.read_text(encoding="utf-8"))

    callers = data["runtime_dispatch"]["callers"]
    assert isinstance(callers, list), f"{node}: callers must be a list"
    assert callers, f"{node}: runtime_dispatch.callers must not be empty"
    for caller in callers:
        caller_path = REPO_ROOT / caller["path"]
        assert caller_path.exists(), (
            f"{node}: caller path '{caller['path']}' does not exist under REPO_ROOT"
        )


def test_dead_candidate_node_merge_sweep_same_head_compute_still_refused() -> None:
    contract = _contract_path("node_merge_sweep_same_head_compute")
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(contract,))
    )
    assert result.needing_trigger == 1
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.node == "node_merge_sweep_same_head_compute"
    assert finding.reason.value == "no-trigger-declared"
