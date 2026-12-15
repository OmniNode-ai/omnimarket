# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host key distribution node names what runs it, so the node trigger declaration check passes on its contract.

The node subscribes to no topic: the ``onex-host-key-distribution`` console script runs it. A change to its contract
puts it under the node trigger declaration check, which refuses a node that declares no caller, schedule, host unit
or on-demand command.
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
NODE = "node_lab_host_key_distribution_effect"
CONTRACT = f"src/omnimarket/nodes/{NODE}/contract.yaml"


def test_the_trigger_declaration_check_passes_on_the_contract() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(CONTRACT,))
    )
    assert result.needing_trigger == 1
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []


def test_the_on_demand_declaration_names_command_and_owner() -> None:
    contract: dict[str, Any] = yaml.safe_load(
        (REPO_ROOT / CONTRACT).read_text(encoding="utf-8")
    )
    triggers = ModelRuntimeDispatchTriggers.model_validate(contract["runtime_dispatch"])
    assert triggers.on_demand is not None
    assert "onex-host-key-distribution" in triggers.on_demand.command
    assert triggers.on_demand.owner.strip()
