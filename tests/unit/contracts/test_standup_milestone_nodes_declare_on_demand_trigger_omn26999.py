# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The standup milestone reader and the Linear snapshot node declare the command that runs them (OMN-26999).

Both contracts subscribe to no topic, so the event bus never starts them, and the Node Trigger Declaration Check refused each
with ``no-trigger-declared`` on the change that added the milestone reader and touched the snapshot node. The typed
``on_demand`` key names the command a person or a lane runs and the owner who answers for it. Each test reads the real
contract file and runs the repository's own trigger declaration check over it.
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
NODES = ("node_standup_milestone_effect", "node_linear_snapshot_effect")


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _contract(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / _contract_path(node)).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


@pytest.mark.parametrize("node", NODES)
def test_the_contract_declares_an_on_demand_command_with_an_owner(node: str) -> None:
    dispatch = _contract(node)["runtime_dispatch"]
    on_demand = ModelRuntimeDispatchTriggers.model_validate(dispatch).on_demand
    assert on_demand is not None, f"{node} declares no runtime_dispatch.on_demand"
    assert f"omnimarket.nodes.{node}" in on_demand.command
    assert on_demand.owner.strip()


@pytest.mark.parametrize("node", NODES)
def test_the_trigger_declaration_check_finds_the_declaration(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(_contract_path(node),))
    )
    assert result.needing_trigger == 1
    assert result.findings == ()
