# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each of the seven merged changes OMN-27495 names has a declared trigger in its node contract.

A node the bus never starts is read by the trigger declaration check. Two are
triggered through another node: the lane work projection consumes an event the
orchestrator publishes, and the ledger outbox drain pass is run by a scheduled node
that takes the runtime tick.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_trigger_declaration_check_effect.handlers.handler_trigger_declaration_check import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models.model_trigger_declaration_check import (
    ModelTriggerCheckRequest,
)

_ROOT = Path(__file__).resolve().parents[3]
_NODES = _ROOT / "src" / "omnimarket" / "nodes"

_DECLARING_NODES = (
    "node_beta_board_effect",
    "node_tenant_cli_effect",
    "node_lane_work_reducer",
    "node_c30_claude_code_plugin_probe_effect",
    "node_c31_local_dashboard_parity_probe_effect",
    "node_hook_spool_reconcile_effect",
)


def _relative_contract(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _event_bus(node: str) -> dict[str, list[str]]:
    contract = yaml.safe_load((_ROOT / _relative_contract(node)).read_text("utf-8"))
    return dict(contract["event_bus"])


@pytest.mark.parametrize("node", _DECLARING_NODES)
def test_node_declares_a_trigger(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(_ROOT), contracts=(_relative_contract(node),))
    )

    assert result.needing_trigger == 1
    assert [f.detail for f in result.findings] == []


def test_lane_work_projection_has_a_producer() -> None:
    consumed = _event_bus("node_projection_lane_work")["subscribe_topics"]
    produced = _event_bus("node_lane_work_orchestrator")["publish_topics"]

    assert consumed
    assert set(consumed) <= set(produced)


def test_ledger_drain_pass_runs_on_the_runtime_tick() -> None:
    scheduled = "node_ledger_outbox_drain_scheduled_effect"
    handler = (
        _NODES / scheduled / "handlers" / "handler_ledger_outbox_drain_scheduled.py"
    )
    composition = (
        _ROOT / "src/omnimarket/handlers/ledger_outbox_drain_scheduled_tick.py"
    )

    assert (
        "onex.intent.platform.runtime-tick.v1"
        in (_event_bus(scheduled)["subscribe_topics"])
    )
    assert "run_outbox_drain_tick(" in handler.read_text("utf-8")
    assert (
        "node_ledger_outbox_drain_effect.handlers.handler_outbox_drain"
        in composition.read_text("utf-8")
    )
