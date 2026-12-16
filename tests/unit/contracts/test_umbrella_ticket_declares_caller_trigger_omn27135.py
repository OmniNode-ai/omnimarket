# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The umbrella ticket compute node declares the file that calls it (OMN-27135).

A change that touched the node made the repository's trigger declaration check refuse its contract with
``no-trigger-declared``: ``runtime_dispatch`` held prose only. The typed ``callers`` key names the repository file that
calls the node. Each test reads the real contract file.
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
NODE = "node_umbrella_ticket_compute"
CONTRACT = f"src/omnimarket/nodes/{NODE}/contract.yaml"


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / CONTRACT).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_contract_declares_a_caller_that_names_the_node() -> None:
    dispatch = _contract()["runtime_dispatch"]
    callers = ModelRuntimeDispatchTriggers.model_validate(dispatch).callers
    assert callers, f"{NODE} declares no runtime_dispatch.callers"
    for caller in callers:
        assert NODE in (ROOT / caller.path).read_text("utf-8")


def test_the_trigger_declaration_check_finds_the_declaration() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(CONTRACT,))
    )
    assert result.findings == ()
