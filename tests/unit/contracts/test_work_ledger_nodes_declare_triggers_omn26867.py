# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Work ledger nodes declare triggers so the declaration check passes (OMN-26867).

Each of the eleven work ledger nodes names the command or lane that runs it via the typed
``runtime_dispatch`` keys the trigger declaration check reads. The check must report zero findings
and exactly one node inspected, except the dead candidate. Additionally, ``node_work_ledger_graph_compute`` must NOT declare
any trigger — it is a dead candidate that stays unchanged.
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

NODES = [
    "node_work_ledger_bus_mirror",
    "node_work_ledger_delegation_mirror",
    "node_work_ledger_emit_effect",
    "node_work_ledger_file_mode_replay_effect",
    "node_work_ledger_graph_query_effect",
    "node_work_ledger_history_import_effect",
    "node_work_ledger_landing_mirror",
    "node_work_ledger_no_file_readings_effect",
    "node_work_ledger_parity_receipt_effect",
    "node_work_ledger_runtime_inventory_effect",
    "node_work_ledger_seq_gap_effect",
]

GRAPH_COMPUTE = "node_work_ledger_graph_compute"


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _dispatch(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / _contract_path(node)).read_text("utf-8"))
    return dict(loaded["runtime_dispatch"])


@pytest.mark.parametrize("node", NODES)
def test_trigger_declaration_check_finds_no_missing_trigger(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(_contract_path(node),))
    )
    assert result.needing_trigger == 1, (
        f"{node}: expected needing_trigger == 1, got {result.needing_trigger}"
    )
    assert result.findings == (), f"{node}: expected no findings, got {result.findings}"


@pytest.mark.parametrize("node", NODES)
def test_node_declares_one_typed_trigger(node: str) -> None:
    triggers = ModelRuntimeDispatchTriggers.model_validate(_dispatch(node))
    declared = [triggers.on_demand, triggers.host_unit, triggers.callers or None]
    assert any(item is not None for item in declared), (
        f"{node} declares no on_demand, host_unit or callers"
    )
    if triggers.on_demand is not None:
        assert triggers.on_demand.command.strip()
        assert triggers.on_demand.owner.strip()


def test_graph_compute_declares_no_trigger() -> None:
    triggers = ModelRuntimeDispatchTriggers.model_validate(_dispatch(GRAPH_COMPUTE))
    assert triggers.on_demand is None
    assert triggers.host_unit is None
    assert not triggers.callers
