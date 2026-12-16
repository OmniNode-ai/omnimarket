# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane PR open consumer declares what runs it and carries no suppression comment (OMN-27013).

The contract subscribes to no topic through ``event_bus`` (a serve process on the host that holds the pushed branch hosts
it), so the repository's trigger declaration check refused it with ``no-trigger-declared``, and the canonical file shape
ratchet refused the handler's new ``type: ignore`` comment. Each test reads the real files of the node.
"""

from __future__ import annotations

import re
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
NODE = "node_lane_pr_open_effect"
PACKAGE = ROOT / "src/omnimarket/nodes" / NODE
CONTRACT = f"src/omnimarket/nodes/{NODE}/contract.yaml"
SUPPRESSION = re.compile(
    r"#\s*(type:\s*ignore|noqa|pragma:\s*no cover|pyright:\s*ignore)"
)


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


def test_no_source_file_of_the_node_carries_a_suppression_comment() -> None:
    offenders = [
        f"{path.relative_to(ROOT)}:{number}"
        for path in sorted(PACKAGE.rglob("*.py"))
        for number, line in enumerate(path.read_text("utf-8").splitlines(), start=1)
        if SUPPRESSION.search(line)
    ]
    assert offenders == []
