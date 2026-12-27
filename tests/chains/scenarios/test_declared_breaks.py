# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every break a node declares still turns its passing cases red (OMN-28227).

Read over the three contracts that declare scenarios. A case that is red on correct
code proves nothing about a break, so it is left to the node's own scenario test.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from omnibase_core.enums.enum_chain_scenario_break import EnumChainScenarioBreak
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_case import (
    ModelChainScenarioCase,
)

from omnimarket.handlers.chain_scenarios.assertions import assert_scenario
from omnimarket.handlers.chain_scenarios.errors import ChainScenarioAssertionError
from omnimarket.handlers.chain_scenarios.model_chain_scenario_overlay import (
    load_overlay,
)
from omnimarket.handlers.chain_scenarios.runner import ChainScenarioNode

pytestmark = pytest.mark.unit

_NODES = (
    "node_golden_chain_sweep",
    "node_projection_work_ledger",
    "node_work_ledger_emit_effect",
)


async def _holds(
    node: ChainScenarioNode,
    case: ModelChainScenarioCase,
    injected_break: EnumChainScenarioBreak | None = None,
) -> bool:
    run = await node.run(case, injected_break)
    try:
        assert_scenario(run, case, node.scenario)
    except ChainScenarioAssertionError:
        return False
    return True


@pytest.mark.parametrize("name", _NODES)
async def test_each_declared_break_turns_a_passing_case_red(name: str) -> None:
    spec = importlib.util.find_spec(f"omnimarket.nodes.{name}")
    if spec is None or spec.origin is None:
        raise AssertionError(f"no node package {name}")
    node = ChainScenarioNode(Path(spec.origin).parent / "contract.yaml", load_overlay())
    passing = [case for case in node.scenario.cases if await _holds(node, case)]

    assert passing
    survived = [
        (case.case_name, declared.value)
        for case in passing
        for declared in case.breaks
        if await _holds(node, case, declared)
    ]
    assert survived == []
