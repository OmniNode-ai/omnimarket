# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Lay a recorded case set on the node's own contract and judge it with the core rules.

The node's contract is read as it is at this revision, the set becomes its
``chain_scenarios`` block and the result is written to a folder named after the
node, then passed to the scenario test generator, which refuses a declaration the
core rules refuse.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.chain_scenarios.model_chain_scenario_overlay import (
    load_overlay,
)
from omnimarket.handlers.chain_scenarios.runner import ChainScenarioNode
from omnimarket.models.model_scenario_test_generation import (
    ModelScenarioTestGenerationRequest,
)
from omnimarket.nodes.node_event_chain_generator_compute.handlers.handler_scenario_test_generator import (
    HandlerScenarioTestGenerator,
)
from tests.chains.scenarios.recorded_trial.sets import built_set

_DATA = Path(__file__).resolve().parent
_NODES = _DATA.parents[3] / "src" / "omnimarket" / "nodes"


def recorded_document(node_name: str) -> dict[str, Any]:
    """The node's contract with the recorded set as its ``chain_scenarios``."""
    laid = built_set(node_name)
    if laid is None:
        text = (_DATA / f"{node_name}.yaml").read_text(encoding="utf-8")
        laid = {"chain_scenarios": yaml.safe_load(text)["scenario"]}
    contract: dict[str, Any] = yaml.safe_load(
        (_NODES / node_name / "contract.yaml").read_text(encoding="utf-8")
    )
    return {**contract, **laid}


def recorded_node(node_name: str, folder: Path) -> ChainScenarioNode:
    """Write the document to ``folder/<node>`` and refuse what the generator refuses."""
    document = recorded_document(node_name)
    target = folder / node_name
    target.mkdir(parents=True, exist_ok=True)
    path = target / "contract.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    result = HandlerScenarioTestGenerator().handle(
        ModelScenarioTestGenerationRequest(
            node_name=node_name, contract_document=document
        )
    )
    if result.status != "ok":
        raise AssertionError(f"{node_name}: the generator refused: {result.issues}")
    return ChainScenarioNode(path, load_overlay())
