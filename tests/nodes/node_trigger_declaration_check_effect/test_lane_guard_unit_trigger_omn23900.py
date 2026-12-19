# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_lane_guard_unit_effect names what runs it, in its contract, checked against the repository.

A change to the node's guard program puts the node in the trigger declaration check's changed set, and the check
refuses a node whose contract names no trigger. The lane engine's launcher runs the guard program directly, so
the contract declares an on-demand command.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_trigger_declaration_check_effect.handlers import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
    ModelTriggerCheckRequest,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = "src/omnimarket/nodes/node_lane_guard_unit_effect/contract.yaml"


def test_lane_guard_unit_declares_a_trigger() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(CONTRACT,))
    )
    assert result.needing_trigger == 1
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []
