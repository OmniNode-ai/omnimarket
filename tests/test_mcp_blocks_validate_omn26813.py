# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every node contract ``mcp:`` block validates under the pinned core (OMN-26813).

``ModelContractMcpConfig`` is the type of ``ModelContractBase.mcp``. Omnimarket
contracts carry keys core's contract models do not declare, so the block is
validated with its owning model rather than the whole file.
"""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.models.contracts.model_contract_mcp_config import (
    ModelContractMcpConfig,
)

_NODES = Path(__file__).resolve().parents[1] / "src" / "omnimarket" / "nodes"


def _contracts_with_mcp() -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for path in sorted(_NODES.rglob("contract.yaml")):
        contract = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(contract, dict) and "mcp" in contract:
            found[path.parent.name] = contract
    return found


_CONTRACTS = _contracts_with_mcp()


def test_discovery_finds_the_known_mcp_contracts() -> None:
    assert {"node_delegate_skill_orchestrator", "node_generation_consumer"} <= set(
        _CONTRACTS
    )


@pytest.mark.parametrize("node", sorted(_CONTRACTS))
def test_mcp_block_validates(node: str) -> None:
    ModelContractMcpConfig.model_validate(_CONTRACTS[node]["mcp"])


@pytest.mark.parametrize("node", sorted(_CONTRACTS))
def test_mcp_tools_name_real_models_and_declared_topics(node: str) -> None:
    contract = _CONTRACTS[node]
    mcp = ModelContractMcpConfig.model_validate(contract["mcp"])
    bus = contract["event_bus"]
    for tool in mcp.tools:
        for dotted in (tool.input_model, tool.output_model):
            module, _, name = dotted.rpartition(".")
            assert hasattr(import_module(module), name), dotted
        assert tool.command_topic in bus["subscribe_topics"]
        assert {tool.completed_topic, tool.failed_topic} <= set(bus["publish_topics"])
