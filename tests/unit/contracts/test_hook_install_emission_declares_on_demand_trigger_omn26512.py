# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook install emission compute node declares the command that runs it (OMN-26512).

The contract subscribes its command topic, but no file of this repository, omniclaude or omnibase_infra builds that request and
posts it, so nothing started the node. The typed ``on_demand`` key names the command a person or a lane runs and the owner who
answers for it. Each test reads the real contract file and runs the repository's own trigger declaration check over it.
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
NODE = "node_hook_install_emission_compute"
CONTRACT = f"src/omnimarket/nodes/{NODE}/contract.yaml"


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / CONTRACT).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_contract_declares_an_on_demand_command_with_an_owner() -> None:
    dispatch = _contract()["runtime_dispatch"]
    on_demand = ModelRuntimeDispatchTriggers.model_validate(dispatch).on_demand
    assert on_demand is not None, f"{NODE} declares no runtime_dispatch.on_demand"
    assert f"onex run-node {NODE}" in on_demand.command
    assert on_demand.owner.strip()


def test_the_on_demand_command_names_the_topic_the_contract_subscribes() -> None:
    contract = _contract()
    topic = contract["runtime_dispatch"]["command_topic"]
    assert topic in contract["event_bus"]["subscribe_topics"]


def test_the_trigger_declaration_check_finds_the_declaration() -> None:
    contract = _contract()
    declared = ModelRuntimeDispatchTriggers.model_validate(contract["runtime_dispatch"])
    assert declared.on_demand is not None
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(CONTRACT,))
    )
    assert result.findings == ()
