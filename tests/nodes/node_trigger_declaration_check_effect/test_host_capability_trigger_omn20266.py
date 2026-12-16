# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_capability_compute names what runs it, in its contract, checked against the repository.

A change to the node's lane toolchain table puts the node in the trigger declaration check's changed set, and
the check refuses a node whose contract names no trigger. The node is run by direct invocation from the lane
toolchain provisioner, the lane reader provisioner and the lane host pool snapshot, so the contract names those
files as callers.
"""

from __future__ import annotations

from pathlib import Path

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
NODE = "node_host_capability_compute"
CONTRACT = f"src/omnimarket/nodes/{NODE}/contract.yaml"


def test_host_capability_compute_declares_a_trigger() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(CONTRACT,))
    )
    assert result.needing_trigger == 1
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []


def test_each_declared_caller_exists_and_names_the_node() -> None:
    contract = yaml.safe_load((REPO_ROOT / CONTRACT).read_text(encoding="utf-8"))
    triggers = ModelRuntimeDispatchTriggers.model_validate(contract["runtime_dispatch"])
    assert triggers.callers
    for caller in triggers.callers:
        text = (REPO_ROOT / caller.path).read_text(encoding="utf-8")
        assert NODE in text, caller.path
