# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Host nodes must declare what runs them in their contract.

The node trigger declaration check refuses a changed node whose contract declares no tick, schedule, host unit,
on-demand command or caller. This runs that check on each host node's own contract in this repository.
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

HOST_NODES = [
    "node_host_pool_alarm_effect",
    "node_host_reconcile_compute",
    "node_host_storage_effect",
    "node_host_table_compute",
    "node_host_table_copies_drift_compute",
    "node_host_thermal_hold_report_effect",
    "node_host_thermal_observe_effect",
]


@pytest.mark.parametrize("node", HOST_NODES)
def test_host_node_contract_declares_what_runs_it(node: str) -> None:
    contract = f"src/omnimarket/nodes/{node}/contract.yaml"
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(contract,))
    )
    assert result.needing_trigger == 1
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []
