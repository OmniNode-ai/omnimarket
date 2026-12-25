# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway terminal, reviewer and workflow gateway modules take their handlers from binding modules."""

from pathlib import Path

import pytest
from omnibase_core.validation.validator_contracts_and_di import ValidatorContractsAndDi

_NODES_DIR = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
_MODULES = (
    "node_gateway_workflow_terminal_effect/handlers/wiring_overlay.py",
    "node_hostile_reviewer_orchestrator/handlers/handler_hostile_reviewer_orchestrator.py",
    "node_workflow_gateway_effect/handlers/http_dependencies.py",
)


@pytest.mark.unit
@pytest.mark.parametrize("module", _MODULES)
def test_module_holds_no_hand_construction(module: str) -> None:
    result = ValidatorContractsAndDi().validate(_NODES_DIR / module)
    lines = [
        issue.line_number
        for issue in result.issues
        if str(issue.code) == "handler_hand_construction"
    ]
    assert lines == []
