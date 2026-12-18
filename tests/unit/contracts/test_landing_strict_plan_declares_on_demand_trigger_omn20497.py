# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing strict plan compute node declares the command that runs it (OMN-20497).

Each test reads the real contract file and runs the repository's own trigger declaration check over it.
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
NODE = "node_pr_landing_strict_plan_compute"
CONTRACT = f"src/omnimarket/nodes/{NODE}/contract.yaml"


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / CONTRACT).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_contract_declares_an_on_demand_command_with_an_owner() -> None:
    dispatch = _contract()["runtime_dispatch"]
    on_demand = ModelRuntimeDispatchTriggers.model_validate(dispatch).on_demand
    assert on_demand is not None, f"{NODE} declares no runtime_dispatch.on_demand"
    assert NODE in on_demand.command
    assert on_demand.owner.strip()


def test_the_trigger_declaration_check_finds_the_declaration() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(CONTRACT,))
    )
    assert result.findings == ()
