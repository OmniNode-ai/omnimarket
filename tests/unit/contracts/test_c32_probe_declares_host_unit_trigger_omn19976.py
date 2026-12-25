# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The C32 auth-boundary probe declares the host unit that runs it (OMN-19976).

The contract names its timer only in a header comment, and declares none of the typed keys the trigger declaration
check reads, so the check judges the node one nothing runs. ``runtime_dispatch.host_unit`` names the unit of the
host installer registry whose timer runs a module of this node. The test reads the real contract and runs the check.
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
NODE = "node_c32_auth_boundary_probe_effect"
CONTRACT = f"src/omnimarket/nodes/{NODE}/contract.yaml"
UNIT = "c32-auth-boundary-probe"


def _dispatch() -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / CONTRACT).read_text("utf-8"))
    return dict(loaded.get("runtime_dispatch") or {})


def test_the_contract_declares_the_host_unit_that_runs_it() -> None:
    host_unit = ModelRuntimeDispatchTriggers.model_validate(_dispatch()).host_unit
    assert host_unit is not None, f"{NODE} declares no runtime_dispatch.host_unit"
    assert host_unit.unit == UNIT


def test_the_trigger_declaration_check_finds_no_missing_trigger() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(CONTRACT,))
    )
    assert result.needing_trigger == 1
    assert result.findings == ()
