# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reaper node's contract declares what runs it and the env settings its code reads (OMN-26087).

Two merge checks read the contract: the trigger declaration check refuses a node that names no
trigger, and the undeclared read check refuses an env read the node's own contract does not
declare with a default.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.nodes.node_trigger_declaration_check_effect.handlers.handler_trigger_declaration_check import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models.model_trigger_declaration_check import (
    ModelTriggerCheckRequest,
)
from omnimarket.nodes.node_undeclared_read_check_compute.handlers.handler_undeclared_read_check import (
    contract_declares,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT_REL = "src/omnimarket/nodes/node_lab_stack_reaper_effect/contract.yaml"


def test_trigger_declaration_check_accepts_the_node() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(CONTRACT_REL,))
    )
    assert result.needing_trigger == 1
    assert result.findings == ()


def test_contract_declares_every_env_read_the_undeclared_read_check_flagged() -> None:
    contract = yaml.safe_load((REPO_ROOT / CONTRACT_REL).read_text(encoding="utf-8"))
    for name in ("ONEX_LANE_MANIFEST", "ONEX_LAB_STACK_LEASE_DIR"):
        assert contract_declares(contract, name), name
