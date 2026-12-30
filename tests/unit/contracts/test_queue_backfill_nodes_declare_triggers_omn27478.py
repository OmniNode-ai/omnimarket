# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue backfill compute and effect nodes each declare the trigger that runs them (OMN-27478).

Both contracts named a trigger in free text (``runtime_dispatch.external_trigger``) but declared none of the typed
keys the trigger declaration check reads, so the check refused each of them as a node nothing runs. Each test reads the
real contract file and runs the repository's own check over it.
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
COMPUTE = "node_queue_backfill_compute"
EFFECT = "node_queue_backfill_effect"
CASES = [
    (COMPUTE, "python -m omnimarket.nodes.node_queue_backfill_effect"),
    (EFFECT, "python -m omnimarket.nodes.node_queue_backfill_effect"),
]


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _dispatch(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / _contract_path(node)).read_text("utf-8"))
    return dict(loaded["runtime_dispatch"])


@pytest.mark.parametrize(("node", "command_part"), CASES)
def test_the_contract_declares_an_on_demand_command_with_an_owner(
    node: str, command_part: str
) -> None:
    on_demand = ModelRuntimeDispatchTriggers.model_validate(_dispatch(node)).on_demand
    assert on_demand is not None, f"{node} declares no runtime_dispatch.on_demand"
    assert command_part in on_demand.command
    assert on_demand.owner.strip()


@pytest.mark.parametrize(("node", "command_part"), CASES)
def test_the_trigger_declaration_check_finds_no_missing_trigger(
    node: str, command_part: str
) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(_contract_path(node),))
    )
    assert result.needing_trigger == 1
    assert result.findings == ()
