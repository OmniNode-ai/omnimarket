# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Four node contracts name what runs them (OMN-27305).

None of the four subscribes to a topic, so the event bus never starts them. Each names the on-demand command and its
owner. Two also have a caller in this repository, which their contract lists under ``runtime_dispatch.callers``: the
auto-merge workflow runs the landing proof gate, and the agent message client adapter runs the agent message node.
The other two write identities and keys, so only the on-demand command runs them.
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
AGENT_MESSAGE = "node_agent_message_effect"
STABILITY_KEY = "node_stability_gateway_key_provision_effect"
PROOF_GATE = "node_landing_proof_gate_compute"
DEV_IDENTITY = "node_dev_identity_provision_effect"
NODES: tuple[str, ...] = (AGENT_MESSAGE, STABILITY_KEY, PROOF_GATE, DEV_IDENTITY)
# node -> (caller file, the text in it that runs the node)
CALLERS: tuple[tuple[str, str, str], ...] = (
    (
        AGENT_MESSAGE,
        "src/omnimarket/nodes/node_agent_message_client_effect/adapter_bus_node.py",
        "HandlerAgentMessage",
    ),
    (
        PROOF_GATE,
        ".github/workflows/auto-merge.yml",
        f"python3 -m omnimarket.nodes.{PROOF_GATE}",
    ),
)


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _triggers(node: str) -> ModelRuntimeDispatchTriggers:
    contract: dict[str, Any] = yaml.safe_load(
        (ROOT / _contract_path(node)).read_text("utf-8")
    )
    return ModelRuntimeDispatchTriggers.model_validate(contract["runtime_dispatch"])


@pytest.mark.parametrize("node", NODES)
def test_the_on_demand_command_runs_the_node_and_has_an_owner(node: str) -> None:
    on_demand = _triggers(node).on_demand
    assert on_demand is not None, f"{node} declares no runtime_dispatch.on_demand"
    assert node in on_demand.command
    assert on_demand.owner.strip()


@pytest.mark.parametrize(("node", "caller", "invocation"), CALLERS)
def test_the_contract_lists_the_file_that_runs_the_node(
    node: str, caller: str, invocation: str
) -> None:
    declared = [entry.path for entry in _triggers(node).callers]
    assert declared == [caller]
    assert invocation in (ROOT / caller).read_text("utf-8")


def test_the_trigger_declaration_check_accepts_the_four_contracts() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(
            root=str(ROOT),
            contracts=tuple(_contract_path(node) for node in NODES),
        )
    )
    assert result.findings == ()
    assert result.needing_trigger == len(NODES)
