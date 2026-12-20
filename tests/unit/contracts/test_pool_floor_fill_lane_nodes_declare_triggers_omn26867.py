# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pool, floor fill and remote lane nodes declare the triggers that run them (OMN-26867).

Ten caller nodes must declare ``runtime_dispatch.callers`` with the file that invokes them, and the
remote lane stop effect must declare ``runtime_dispatch.on_demand`` with its command and owner.
The dead candidate ``node_floor_fill_owner_count_compute`` is left alone and still fails the check.
Each test reads the real contract file and runs the repository's own check over it.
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

CALLER_CASES = [
    (
        "node_claude_pool_limit_recheck_compute",
        "src/omnimarket/nodes/node_claude_token_pool_effect/handlers/handler_claude_token_rotation_tick.py",
    ),
    (
        "node_claude_pool_revoke_recheck_compute",
        "src/omnimarket/nodes/node_claude_token_pool_effect/handlers/handler_claude_token_rotation_tick.py",
    ),
    (
        "node_claude_pool_revoke_staleness_compute",
        "src/omnimarket/nodes/node_claude_token_pool_effect/handlers/handler_claude_token_rotation_tick.py",
    ),
    (
        "node_claude_pool_revoke_cause_compute",
        "src/omnimarket/nodes/node_claude_token_pool_effect/runtime_claude_token_pool.py",
    ),
    (
        "node_claude_pool_store_adopt_compute",
        "src/omnimarket/nodes/node_claude_pool_refill_effect/handlers/handler_claude_pool_refill.py",
    ),
    (
        "node_floor_fill_alarm_effect",
        "src/omnimarket/nodes/node_floor_fill_orchestrator/runtime_floor_fill_orchestrator.py",
    ),
    (
        "node_floor_fill_candidates_compute",
        "src/omnimarket/nodes/node_floor_fill_orchestrator/orchestration/core.py",
    ),
    (
        "node_floor_fill_lines_compute",
        "src/omnimarket/nodes/node_floor_fill_orchestrator/orchestration/core.py",
    ),
    (
        "node_floor_fill_reducer",
        "src/omnimarket/nodes/node_floor_fill_orchestrator/orchestration/core.py",
    ),
    (
        "node_remote_lane_close_compute",
        "src/omnimarket/nodes/node_remote_lane_start_orchestrator/orchestration/core.py",
    ),
]

ON_DEMAND_NODE = "node_remote_lane_stop_effect"
ON_DEMAND_COMMAND_PART = "python -m omnimarket.nodes.node_remote_lane_stop_effect"

DEAD_NODE = "node_floor_fill_owner_count_compute"


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _dispatch(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / _contract_path(node)).read_text("utf-8"))
    return dict(loaded["runtime_dispatch"])


@pytest.mark.parametrize(("node", "expected_path"), CALLER_CASES)
def test_the_contract_declares_callers_with_the_expected_path(
    node: str, expected_path: str
) -> None:
    triggers = ModelRuntimeDispatchTriggers.model_validate(_dispatch(node))
    assert triggers.callers is not None, f"{node} declares no runtime_dispatch.callers"
    paths = [c.path for c in triggers.callers]
    assert expected_path in paths, (
        f"{node} callers {paths} does not contain {expected_path}"
    )


def test_the_stop_effect_declares_an_on_demand_command_with_an_owner() -> None:
    on_demand = ModelRuntimeDispatchTriggers.model_validate(
        _dispatch(ON_DEMAND_NODE)
    ).on_demand
    assert on_demand is not None, (
        f"{ON_DEMAND_NODE} declares no runtime_dispatch.on_demand"
    )
    assert ON_DEMAND_COMMAND_PART in on_demand.command
    assert on_demand.owner.strip()


@pytest.mark.parametrize(
    "node",
    [node for node, _ in CALLER_CASES] + [ON_DEMAND_NODE],
)
def test_the_trigger_declaration_check_finds_no_missing_trigger(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(_contract_path(node),))
    )
    assert result.needing_trigger == 1
    assert result.findings == ()


def test_the_dead_candidate_still_fails_the_trigger_declaration_check() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(_contract_path(DEAD_NODE),))
    )
    assert result.needing_trigger == 1
    assert len(result.findings) == 1
