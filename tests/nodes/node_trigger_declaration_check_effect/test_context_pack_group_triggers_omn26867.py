# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Seven context pack and compaction nodes name the file that runs each, checked against the repository."""

from __future__ import annotations

from pathlib import Path
from typing import Any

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
    "node_context_pack_builder_compute",
    "node_context_pack_render_compute",
    "node_context_source_guidance_effect",
    "node_context_source_ledger_effect",
    "node_context_pack_orchestrator",
    "node_context_compaction_orchestrator",
    "node_context_compaction_manifest_compute",
]


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


@pytest.mark.parametrize("node", NODES)
def test_each_node_that_needs_a_trigger_declares_one(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(_contract_path(node),))
    )
    assert result.needing_trigger == 1
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []


@pytest.mark.parametrize("node", NODES)
def test_contract_runtime_dispatch_callers_exist_and_reference_node(node: str) -> None:
    contract_file = REPO_ROOT / "src" / "omnimarket" / "nodes" / node / "contract.yaml"
    with open(contract_file, encoding="utf-8") as f:
        contract: dict[str, Any] = yaml.safe_load(f)

    callers = contract["runtime_dispatch"]["callers"]
    assert isinstance(callers, list)
    assert len(callers) > 0

    for caller in callers:
        caller_path = caller["path"]
        resolved = REPO_ROOT / caller_path
        assert resolved.exists(), f"Caller path does not exist: {caller_path}"
        text = resolved.read_text(encoding="utf-8")
        assert node in text, f"File '{caller_path}' does not contain node name '{node}'"
